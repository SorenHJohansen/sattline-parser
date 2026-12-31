# Public API

The supported public surface is the names listed in
`sattline_parser.__all__`, `sattline_parser.api.__all__`,
`sattline_parser.ast.__all__`, `sattline_parser.outcomes.__all__`,
`sattline_parser.semantics.__all__`, `sattline_parser.revisions.__all__`,
`sattline_parser.review.__all__`,
`sattline_parser.types.__all__`,
`sattline_parser.formatting.__all__`, `sattline_parser.serialization.__all__`,
`sattline_parser.preprocessing.__all__`, `sattline_parser.validation.__all__`,
`sattline_parser.project.__all__`, and `sattline_parser.builtins.__all__`, plus
the documented `sattline` command and its JSON schemas. Submodule paths not
listed there are internal and may change between releases. The modules under
`sattline_parser.models` and `sattline_parser.transformer` are internal
implementation modules: import the model through `sattline_parser.ast`, which
publishes it, and import `SLTransformer` from the top-level package.

## Import doors

```mermaid
flowchart LR
    TOP["sattline_parser<br/>top-level __all__"] --> CORE["parse and preprocess surface"]
    TOP --> ASTTYPES["AST and diagnostic types"]
    TOP --> GRAPH["graphics entry points"]
    AST["sattline_parser.ast<br/>full model surface"] --> ASTTYPES
    INTERNAL["sattline_parser.models<br/>internal implementation"] -.->|published by| AST
    FAÇADE["sattline_parser.api"] --> CORE
    FAÇADE --> VALID["validate_basepicture"]
    FACTS["sattline_parser.types<br/>scalar type facts"] --> VALIDATION["validation type facts"]
    OUTCOMES["sattline_parser.outcomes<br/>shared resolution outcomes"] --> ASTTYPES
    SEMANTICS["sattline_parser.semantics<br/>outcomes, records, scopes, leaf expansion"] --> OUTCOMES
    SEMANTICS --> VALIDATION
    REVIEW["sattline_parser.review<br/>source-preserving review rows"] --> CORE
    REVIEW --> MODELS
    FORMAT["sattline_parser.formatting<br/>AST rendering and source"] --> MODELS
    SERIAL["sattline_parser.serialization<br/>JSON-friendly data"] --> MODELS
```

Use the top-level package for ordinary parsing. Use `sattline_parser.api` when
you want the parser pipeline in one import; every documented top-level export is
resolved lazily from its defining module, including the graphics and
distribution entry points from the project layer, so importing
`sattline_parser` or `sattline_parser.api` does not load
`sattline_parser.project`. Use `sattline_parser.ast` when you
need the model itself. Use `sattline_parser.types` for scalar type facts and
literal inference, `sattline_parser.semantics` for the shared outcome model,
owner-aware record graph, lexical scopes, and leaf expansion,
`sattline_parser.review` for the
compact source-preserving review rows, `sattline_parser.outcomes` for shared
policy-free resolution outcomes, `sattline_parser.formatting` to render expressions, statements, and
whole files, and `sattline_parser.serialization` to turn the model into
JSON-friendly data.

## Parse and preprocess

| Name | Exported from | Signature summary | Returns |
| --- | --- | --- | --- |
| `parse_source_text` | both | `(src, *, parser=None, transformer=None, debug=None, source_path=None, log_failures=True)` | `BasePicture` |
| `parse_source_file` | both | `(code_path, *, parser=None, transformer=None, debug=None, log_failures=True)` | `BasePicture` |
| `parse_source_bytes` | both | `(raw_bytes, *, parser=None, transformer=None, debug=None, source_path=None, log_failures=True)` | `BasePicture` |
| `parse_and_validate` | both | same options as `parse_source_text`, plus `external_datatypes=()`, `external_moduletype_defs=()`, `allow_unresolved_external_datatypes=False`, `rules=None` | `(BasePicture, tuple[Diagnostic, ...])` |
| `create_parser` | both | `()` | `Lark` |
| `build_lark_parser` | `api` | `(*, start="start", propagate_positions=True)` | `Lark` |
| `describe_parse_error` | both | `(exc, source_text=None, *, source_document=None)` | `ParseErrorDetails`; with `source_text=None` the position is kept and no excerpt is produced |
| `PARSE_FAILURES` | `api` | tuple of exception types | the invalid-input contract: `UnexpectedInput`, `ValueError`, `UnicodeError`, `OSError` |
| `source_line_at` | `api` | `(source_text, line)` | the original source line, split at CRLF, LF, or a lone CR |
| `split_source_lines` | both | `(source_text)` | every source line, using the same CRLF, LF, and lone CR rule as `source_line_at` and `SourceDocument.line_col` |
| `SourceTooDeepError` | both | `(limit, *, line=None, column=None, pos_in_stream=None)` | `UnexpectedInput` subclass for an over-deep structure |
| `MAX_SOURCE_DEPTH` | both | `256` | Maximum structural depth accepted by `parse_source_text` |
| `is_compressed` | top-level, `preprocessing` | `(text)` | `bool` |
| `is_coded` | `preprocessing` | `(data)` | `bool`; true for a byte-coded stream header |
| `decode_coded_stream` | `preprocessing` | `(data)` | decoded `str`; raises `PreprocessError` on malformed framing |
| `decode_compressed` | `preprocessing` | `(text, mapping)` | decoded `str` using the supplied marker table |
| `PreprocessError` | `preprocessing` | `ValueError` subclass | malformed compressed or coded input |
| `SCANNER_TOKENS` | `preprocessing` | read-only mapping | compact marker to source spelling |
| `MAX_IDE_LINE_LENGTH` | `preprocessing` | `135` | canonical `render_ide_text` width |
| `preprocess_source` | top-level, `preprocessing` | `(text)` | `SourceDocument` |
| `SourceDocument` | `preprocessing` | `(original_text, normalized_text, char_map=None)` | provenance object with the read-only `char_map` property (`None` for an identity document), `map_position`, `map_range`, `line_col`, and `is_decoded_range` |
| `preprocess_sl_text` | top-level, `preprocessing` | `(text)` | `(decoded_text, marker_mapping)` |
| `render_ide_text` | both | `(text)` | `str` with CRLF and IDE-safe lines |
| `decode_source_bytes` | `api` | `(raw_bytes, *, debug=None, source_path=None, log_failures=True)` | decoded `str` |
| `load_source_text` | `api` | `(code_path, *, debug=None)` | decoded `str` |
| `read_text_cp1252` | `api` | `(path)` | strict cp1252 `str` |
| `source_text_for_parse` | `api` | `(code_path, *, debug=None, log_failures=True)` | text for `parse_source_text` |
| `SLTransformer` | top-level | Lark `Transformer_NonRecursive` subclass | builds the AST from a Lark tree |

`parse_source_text` and `parse_source_file` are the ordinary entry points.
`parse_source_bytes` is for a caller that already read the source and needs to
keep the exact bytes it parsed, such as the project cache, which identifies an
entry by their digest. `parse_and_validate` is the opt-in single-source
validation. `preprocess_source`
returns a `SourceDocument`, and the class itself is importable from
`sattline_parser.preprocessing`. The rest are power-user helpers for tooling
that needs an intermediate stage.

### Exception contract

`PARSE_FAILURES` separates invalid source from a defect. Catch it when a failure
should become a finding or a diagnostic:

| Group | Covers |
| --- | --- |
| `UnexpectedInput` | grammar, matcher, transform rejection, and `SourceTooDeepError` |
| `ValueError` | preprocessing, coded-stream, and transformer value errors (`PreprocessError` is one) |
| `UnicodeError` | an undecodable byte outside a comment body |
| `OSError` | an unreadable file |

Anything else is a defect in the parser or the caller's transformer, and
propagates instead of being reported as a broken source. In particular,
`RuntimeError` (a transformer returning the wrong type) is not part of the
contract. Catch `PARSE_FAILURES` rather than testing exception types by name.

`source_line_at` is the excerpt lookup every diagnostic uses. It splits at
CRLF, LF, or a lone CR, the same line-break definition the grammar and
`SourceDocument.line_col` use, so a CR-only document reports the quoted line it
reports the number for. A form feed or a vertical tab is content, not a line
break. `split_source_lines` returns the whole split with that same rule, so a
consumer that needs line numbers does not need its own subtly different
splitter. A trailing terminator produces a final empty line.

## Declaration revision facts

`sattline_parser.revisions` derives on-demand revision facts from a parsed
`BasePicture` and the exact decoded source text. The names are re-exported by
`sattline_parser.api` and the top-level package; importing the core module or
its façade does not load `sattline_parser.project`.

| Name | Meaning |
| --- | --- |
| `declaration_revisions` | `(picture, source_text, *, context=None)` returns a `DeclarationRevisionInventory` |
| `compare_declaration_revisions` | `(before, after)` returns a `RevisionComparison` |
| `DeclarationKind` | `BASE_PICTURE`, `MODULE`, `FRAME_MODULE`, `MODULE_TYPE`, `RECORD`, and `MODULE_INSTANCE` |
| `UnitKind` | `PROGRAM`, `LIBRARY`, and `UNKNOWN` |
| `DatecodePresence` | `PRESENT`, `ABSENT`, and `NOT_APPLICABLE`; module type instances have no datecode slot |
| `DatecodeConflictState` | `NONE` or `CONFLICT` for every member of a conflicting group |
| `RevisionUnitContext` | Folded owner and library keys, display spellings, file name, source key, and unit kind |
| `DeclarationRevisionIdentity` | Display `path_key`, occurrence-qualified `qualified_path_key`, and matching key `(owner_key, library_key, unit_kind, kind, qualified_path_key)` plus `instance_type_key` for module instances |
| `DeclarationRevision` | One declaration's identity, written name and paths, context, range and end position, written and effective datecodes, presence, conflict, duplicate occurrence facts, completeness, and trust |
| `DeclarationRevisionInventory` | Every revision of one unit in source and section order, with `complete`, `conflicts`, `duplicates`, and `by_identity_key` views |
| `RevisionComparisonStatus` | `UNCHANGED`, `CHANGED`, or `FALLBACK` |
| `RevisionFallbackReason` | `IDENTITY_MISMATCH`, `ABSENT_DATECODE`, `DATECODE_NOT_APPLICABLE`, `CONFLICT`, `DUPLICATE`, or `INCOMPLETE_SOURCE_RANGE` |
| `RevisionComparison` | Comparison status, optional fallback reason, and the compared revisions |

All identity components use `fold_identifier`; written spellings and display
paths are kept separately. Canonical declaration paths append folded module
names or synthetic `TypeDef:<name>` segments under the root `()` of
`BasePicture`. `path_key` retains those folded names for display.
`qualified_path_key` pairs each segment with its occurrence index among
same-named siblings in the same parent scope, and `identity_key` uses that
qualified path. Inserting or removing a same-named sibling can therefore
shift later identities and cause a guarded comparison to fall back.
`DeclarationRevision` exposes `identity_key`, `complete`, and
`trusted_for_reuse` properties. `full_range` comes from `BasePicture`,
`SingleModule`, `FrameModule`, and `ModuleTypeInstance`;
`DataType` and `ModuleTypeDef` use `declaration_span`. End line and column use
the CRLF, LF, and lone CR rule of `split_source_lines`; missing or invalid
ranges leave the fact incomplete.

Duplicate and conflict grouping is unit-wide by folded name and kind for
records and module types. Modules, frame modules, and module instances group
by their full qualified path and kind, plus folded instance type for module
instances, so repeated sibling occurrences have distinct revision identities.
Language validation separately owns rules that forbid repeated sibling names.
A base picture groups by owner context. Every member of an actual duplicate
or conflict group is marked; absent datecodes never create conflicts, and
duplicate same-datecode records are duplicates without a conflict. Revision
facts report conflicts independently of `LoadValidation` modes.

`compare_declaration_revisions` returns `UNCHANGED` only for matching identity,
complete facts, present equal effective datecodes, and no conflict or
duplicate. Matching trusted declarations with different effective datecodes
return `CHANGED`; consumers then take their normal semantic path. Every missing,
unproven, conflicting, duplicate, or incomplete case returns `FALLBACK` with
an explicit `RevisionFallbackReason`. Equal effective datecodes are the trust
proof; no per-declaration content hash is computed.

`declaration_group_key`, `datecode_version_groups`, and
`datecode_conflict_message` are the pure shared grouping and conflict message
helpers used by both inventory construction and project `SL-V057` reporting.
They stay module exports of `sattline_parser.revisions` rather than top-level
parser exports.

## Grammar vocabulary

| Name | Exported from | Description |
| --- | --- | --- |
| `constants` | top-level | Module of `Final` grammar constants: terminal names, tree tags, property-map keys, and grammar values used by the lexer and transformer |
| `fold_identifier` | top-level | Cached CP1252 identifier fold `(name)` returning the canonical language identity key, shared with `UnitIdentity.of(name).key` |

## Validation

| Name | Signature summary | Returns |
| --- | --- | --- |
| `validate_basepicture` | `(bp, *, external_datatypes=(), external_moduletype_defs=(), allow_unresolved_external_datatypes=False, check_depth=True, rules=None, owner_of=None, record_resolver=None, validation_context=None, unit_key=None)` | `tuple[Diagnostic, ...]`; `rules` filters active rule ids or enum names and `None` keeps every rule; `owner_of` and `record_resolver` keep nested record field types owner-aware; `validation_context` and `unit_key` share per-load construction |
| `ValidationLoadContext`, `UnitValidationContext` | exported from `sattline_parser.validation` | per-load owner-aware validation construction cache and its immutable per-unit input value |
| `filter_diagnostics` | `(diagnostics, rules)` | `tuple[Diagnostic, ...]` from `sattline_parser.validation.rules`; `None` returns all diagnostics unchanged |
| `semantic_diff`, `module_snapshots`, `module_fingerprints` | see [ast.md](ast.md#semantic-fingerprint-and-node-kinds) | parser-core semantic module diff API, also exported from `sattline_parser.diff` and the top-level package |
| `Diagnostic` | dataclass `(code, message, span=None)` | value |
| `DiagnosticCode` | `StrEnum` of stable `SL-V###` ids | value |

`validate_basepicture` is re-exported by both `sattline_parser` and
`sattline_parser.api`. The `Diagnostic` type and codes are re-exported by
`sattline_parser`. Standalone validation creates a fresh
`ValidationLoadContext`; a project load shares one attached to
`SattLineProject.validation_context`, and every cache is keyed by unit owner and
visible definitions so no definition leaks across units or libraries.

### Rule registry

`validation/rules.py` gives every `DiagnosticCode` one `Rule` with an id, enum
name, scope, status, summary, and optional details. The
registry is exported from `sattline_parser.validation`:

| Name | Signature summary | Returns |
| --- | --- | --- |
| `RULES` | tuple of every rule, in enum order | `tuple[Rule, ...]` |
| `RULES_BY_ID`, `RULES_BY_NAME` | case-folded id and name lookups | `dict[str, Rule]` |
| `RULES_BY_CODE` | lookup by `DiagnosticCode` member | `dict[DiagnosticCode, Rule]` |
| `find_rule` | `(value)` accepts `SL-V019` or `UNDEFINED_VARIABLE` | `Rule`, or `None` |
| `require_rule` | `(value)` like `find_rule`, but raises `UnknownRuleError` | `Rule` |
| `UnknownRuleError` | raised for an unknown id or name; carries close matches | `ValueError` subclass |
| `render_markdown_table` | `(*, include_retired=True)` renders the registry as Markdown | `str` |
| `Rule` | metadata dataclass with status, and derived `id`, `name`, `enabled` | value |
| `RuleScope` | `DECLARATIONS`, `CODE`, `SFC`, `MAPPINGS`, `PROJECT` | `StrEnum` |
| `RuleStatus` | `ACTIVE`, `RETIRED`, `UNIMPLEMENTED` | `StrEnum` |

The registry is metadata, not an execution switch. `validate_basepicture` still
runs the full strict pass; `sattline rules` and the documentation table read the
registry, and `render_markdown_table` produces the table in
[validation.md](validation.md). `RETIRED_CODES` is derived from it.

## Shared resolution outcomes

`sattline_parser.outcomes` is the public, policy-free result model shared by
validation and project resolution. It imports neither validation nor project.
Validation and project facts adapt their internal status families through
exhaustive adapters, so consumers do not interpret raw status enums.

| Name | Meaning |
| --- | --- |
| `ResolutionOutcome` | Immutable result carrying kind, closed reason, selected target or owner, explicit candidates, inherited origin, path or field, evidence span or scope, and language payload such as alias chain or source storage |
| `OutcomeKind` | `RESOLVED`, `UNRESOLVED`, `AMBIGUOUS`, `INHERITED`, or `UNPROVEN` |
| `OutcomeReason` | Closed vocabulary covering compatibility, selection and ownership, scope and closure, shape and field, cycles and limits, ambiguity, journal layout and association, and event outcomes |
| `OutcomeOrigin` | Provenance origin for an inherited value or candidate |
| `OutcomeStorage` | Public snapshot of one storage identity |
| `OutcomeCandidate` | One explicit candidate in an ambiguous outcome |
| `OutcomeLink`, `OutcomeSourceKind` | One alias or mapping hop and its source form inside inherited provenance |

Construction validates the kind and payload combination: ambiguous outcomes
carry at least two explicit candidates, inherited outcomes carry
`inherited_from`, and unresolved, ambiguous, and unproven outcomes carry a
non-`NONE` reason. Compatibility outcomes such as literal conversion, type
mismatch, stale mapping, and budget limits keep their own reason codes. The
model carries no severity, rule, finding, or policy verdict. New semantic and
CLI fact surfaces use these outcomes, and `sattline_parser.semantics` re-exports
the model with the record graph and leaf expansion APIs.

## Shared record graph and leaf expansion

`sattline_parser.semantics` is the public façade over the shared outcome model,
the owner-aware record graph, lexical scopes, and reusable leaf expansion. It
imports validation and outcomes, never project. `ProjectIndex.type_graph(unit)`
returns the public `RecordGraph` for a loaded unit.

| Name | Meaning |
| --- | --- |
| `RecordGraph` | Immutable public graph facade over the canonical internal graph; build with `from_datatypes` or `from_basepicture` |
| `RecordOwner`, `RecordOwnerKind` | Public owner identity and kind (`local`, `dependency`, `unit`, `builtin`) |
| `RecordShape`, `RecordShapeKind` | Shape facts for `declared`, `builtin`, `fieldless`, `opaque`, and `untranscribed` records |
| `RecordType`, `RecordField` | Public record type with owner, shape, span, and ordered fields; fields carry datatype, state, const, modifiers, and declaration |
| `RecordResolution`, `FieldResolution`, `FieldPathResolution` | Results carrying the shared `ResolutionOutcome` plus the resolved record, field, or field sequence |
| `expand_leaf_paths` | Expands one record type into `LeafPath` values and `LeafExpansionIssue` evidence |
| `LeafExpansion`, `LeafPath`, `LeafExpansionIssue` | Expanded leaves and structured issue evidence |
| `LeafOrder`, `LeafIssueKind` | Order (`source` or `legacy`) and closed issue kinds |
| `variable_modifiers` | Shared modifier derivation used by the graph, index, and storage projections |

`RecordGraph.lookup_record`, `lookup_field`, and `lookup_field_path` accept an
explicit `RecordOwner`, or `unit` and `library` ownership. Lookup switches owner
at each nested record. Local declarations win over selected dependencies, which
win over builtins. Duplicate local records produce an `AMBIGUOUS` outcome with
explicit candidates. Missing fields on a known shape are unresolved; access on
an opaque or untranscribed shape is unproven. `RecordShapeKind.FIELDLESS` is
distinct from `RecordShapeKind.OPAQUE` and `RecordShapeKind.UNTRANSCRIBED`.

Public record and field conversion is cached per graph in a bounded LRU keyed
by the internal record definition and its current field mapping, so repeated
lookups return the same immutable `RecordType` and `RecordField` instances.
A changed underlying field mapping rebuilds the public record on the next
lookup. A graph derived with additional owner contexts has its own cache, and
no public record crosses graphs whose owner mappings differ. There is no
process-global mutable cache.

`expand_leaf_paths(graph, root_type, *, owner=None, unit=None, library=None,
field_path=(), max_depth=None, order=LeafOrder.SOURCE, on_issue=None)` reports
cycles, unknown records, ambiguous records, opaque types, unknown fields, and
unproven shapes through policy-free `LeafExpansionIssue` values. Issue order is
deterministic for `LeafOrder.SOURCE` and the historical helper order for
`LeafOrder.LEGACY`. The callback receives the same issues on every call,
including cached calls. The structural result and issue tuple are cached per
graph in a bounded LRU keyed by graph identity, owner, root type, and options;
there is no process-global mutable cache. The public expansion does not emit a
terminal record path for a fieldless, opaque, unknown, or cyclic shape; the
historical legacy helper uses an internal option to emit those terminal paths,
and `LeafOrder.LEGACY` preserves its leaf order.

## Shared lexical scopes and resolution

`sattline_parser.semantics` also publishes typed read-only lexical scopes,
mapping binding resolution, parameter aliases, and `GLOBAL` climbing. The public
surface wraps the canonical `ScopeBuilder` and mapping resolver, and every
lookup returns a shared `ResolutionOutcome` instead of collapsing missing,
blocked, inactive, broken, or unproven results into `None`.

| Group | Names |
| --- | --- |
| Graphs and scopes | `ScopeGraph`, `LexicalScope`, `ScopeKind`, `ScopeOrigin`, `VisibleDefinitions` |
| Declarations and mappings | `ScopeDeclaration`, `ScopeMapping`, `MappingSourceKind`, `FieldAvailability`, `SequenceKind`, `GeneratedSequenceDeclaration`, `available_fields` |
| Results | `ScopeDeclarationResolution`, `ScopeVariableResolution`, `ScopeBindingResolution`, `ScopeGlobalResolution`, `ScopeModuleTypeResolution`, `ScopePathResolution` |
| Functions | `resolve_name`, `resolve_variable`, `resolve_mapping`, `resolve_global`, `resolve_moduletype` |

`ScopeGraph.from_basepicture(picture, *, record_graph=None,
visible_definitions=None, owner=None)` exposes the root scope and `scope_at`
lookup by module path. `LexicalScope` exposes `lookup`, `resolve_variable`,
`resolve_mapping`, `resolve_global`, and parent, caller, formal, and frame
relationships. Public scopes preserve declarations, parameters, mappings,
generated sequence declarations, field-prefix reconstruction through the public
record graph, transitive alias chains, const/state/writable facts, and explicit
`GLOBAL` outcomes for top, cycle, capability, missing source, and unknown field.
`VisibleDefinitions` applies later-entry precedence, matching ordered
visibility. Project callers reach the same owner-aware scope graph through
`ProjectIndex.scope_graph(unit)`; `_lookup_global` routes through the shared
`resolve_global` resolver. `ScopeMapping.source_text` returns the written
mapping source text, preserving the `GLOBAL` prefix and literal spelling.

## Type facts

`sattline_parser.types` is the public door for the scalar type facts the parser
and its validation share. It re-exports the pure inference, normalization, and
compatibility helpers from the validation layer. Expression typing that needs a
validation scope stays internal behind `validate_basepicture`.

| Group | Names |
| --- | --- |
| Core type | `ScalarDatatype` |
| Families | `TypeFamily`, `datatype_family`, `family_of`, `is_numeric`, `is_numeric_datatype`, `is_boolean`, `is_boolean_datatype`, `is_string_simple_type`, `is_anytype_datatype` |
| Datatype names | `normalize_builtin_datatype`, `format_datatype`, `suggest_datatype_name` |
| Dotted names and records | `split_dotted_name`, `resolve_variable_field_datatype`, `FieldGraph`, `FieldSpec` |
| Literals | `infer_literal_datatype`, `literal_matches_expected_datatype`, `is_valid_duration_literal`, `is_valid_time_literal`, `has_time_literal_marker`, `extract_time_literal`, `expression_is_zero_literal` |
| Compatibility | `assignment_type_matches`, `builtin_type_matches`, `merge_numeric_types`, `merge_compatible_types` |

`infer_literal_datatype` returns `ScalarDatatype | str | None`. A time literal
returns the grammar marker string `"Time_Value"`, not `ScalarDatatype.TIME`,
because the marker is compared against the declared datatype before the value
is parsed. Use `has_time_literal_marker`, or compare through
`literal_matches_expected_datatype`, when the distinction matters.

`FieldGraph` is the structural protocol for a record graph. A consumer's own
graph passes to `resolve_variable_field_datatype` when it exposes
`field(record_type, field_name)`. `FieldSpec` is the field result, which exposes
`datatype`. The base value is an `ast.Variable`.

## Formatting

`sattline_parser.formatting` renders AST values in a readable SattLine-like
notation. `formatting/formatter.py` adds no dependency of its own beyond the AST
expression nodes, so a consumer can use it for message text without adopting a
validation API. The supported contract covers the function names and their
documented signatures; the exact rendered string is display output, not a
serialization format.

| Name | Signature summary | Returns |
| --- | --- | --- |
| `format_expr` | `(expr, indent="    ")` | expression or statement text |
| `format_list` | `(items, indent="    ", align_variables=True, inline_if_singleline=False)` | list text |
| `format_optional` | `(obj)` | `str(obj)` or `"None"` |
| `format_seq_nodes` | `(nodes, indent="    ")` | sequence text |
| `format_source` | `(picture, *, indent="    ")` | canonical source text for a whole `BasePicture` |
| `format_module` | `(module, *, indent="    ")` | source text for one `ModuleDef` block |
| `UnsupportedFormattingError` | `(message)` | raised when the model cannot place or spell a value in source order |

`format_source` renders a parsed file back to canonical SattLine source that
parses to an equal tree. It is a formatter, not a lossless printer: whitespace
and numeric spelling are normalised, and the model keeps structure rather than
layout. Every round-trip corpus fixture (`valid/` and `edge_cases/`) round-trips,
including graphics, interactor bodies, coordinate tails, clipping tails, and
falsy parameter mappings. The `invalid/` fixtures fail strict validation by
design and are not part of that set.

A parsed model always records where a tail was written: `ModuleHeader.coordinate_tails`,
`ClippingClause.corner_tails`, `GraphObject.properties["coord_tails"]`, and
`InteractProperties["coord_tails"]` group the tails per value. The formatter
raises `UnsupportedFormattingError` when the model cannot place or spell a value
where it was written:

| Shape | Why |
| --- | --- |
| a hand-assembled model with a tail but no positional grouping | the value the tail followed is unknown |
| a parameter mapping with no source literal | the written literal is absent from the model |
| a `time_value` payload with more than one key | the written keyword is not modelled |
| more than two module-header description comments | the grammar has one comment position before `Invocation` and one after it |
| a plain coordinate tail written after a nested `ClippingBounds` annotation | the written order of the coordinate is not known |
| interactor clauses whose per-kind order and written order disagree | the source interleaving is not known |

It also refuses a layout that carries only one of `position` and `size`, an
unmodelled module-section kind, an unknown coordinate shape, and a tail with no
modelled owner. The output is display text, not a supported interchange format.

## Review

`sattline_parser.review` produces a compact, source-preserving review dump of
one parsed source unit. It walks the AST in source order and never renders
source through the formatter.

| Name | Signature summary | Returns |
| --- | --- | --- |
| `review_source_text` | `(src, *, name=None, coded=False, module=None, kinds=None, start_line=None, end_line=None, outline=False, include_comments=True, include_literals=True, limit=None, log_failures=True)` | `ReviewDocument` |
| `review_source_picture` | `(picture, src, *, name=None, coded=False, module=None, kinds=None, start_line=None, end_line=None, outline=False, include_comments=True, include_literals=True, limit=None)` | `ReviewDocument` |
| `review_source_file` | `(path, *, module=None, kinds=None, start_line=None, end_line=None, outline=False, include_comments=True, include_literals=True, limit=None, log_failures=True)` | `ReviewDocument` |
| `ReviewDocument` | `encoding`, `program`, `rows`, `name`, `to_json()`, `to_text()` | document value |
| `ReviewRow` | `kind`, `module_path`, `name`, `line`, `column`, `start`, `end`, `source`, `written`, `clamped`, `comments`, `detail`, `to_json()`, `to_text()` | row value |
| `ReviewText` | `from_bytes(raw, *, name=None, log_failures=False)` and decoded input fields | decoded input value |

Rows cover modules, module instances, equations, sequences, steps,
transitions, subsequences and substeps, expressions, numeric literals,
statements, and comments, ordered by original source start offset, line, and
column. `review_source_picture` builds the same document from an already parsed
`BasePicture` and the exact decoded source text whose coordinates its spans use,
without decoding or parsing again. Each row carries its module path, span, and exact original source
slice. For plain and marker-compressed input the slice comes from the original
compressed text; for a coded stream it comes from the decoded text that the
parser used. `written` and `clamped` are preserved, and `detail` is a read-only
mapping of structured metadata for the row kind; reading a value returns a
copy. `comments` is a tuple of comment strings. The parser's provenance pipeline
supplies the coordinates, so a span slice always matches the text the parser
saw. `module` accepts a module path prefix or module-type name and rejects an
unmatched selector with `ReviewFilterError`; `kinds` accepts singular or plural
aliases, comma-separated values, or a sequence; `start_line` and `end_line`
bound the inclusive one-based line range; `outline` keeps structural rows;
`include_comments` and `include_literals` hide those groups; and `limit` stops
after that many rows.

## Serialization

`sattline_parser.serialization` turns the model into JSON-friendly data, so a
consumer does not need its own walker. The conversion is structural: every
dataclass field is emitted under its own name, so a model field appears without
a serializer change. The output is a data view, not a supported file format;
the documented JSON schemas of the CLI are the stable contract.

| Name | Signature summary | Returns |
| --- | --- | --- |
| `to_jsonable` | `(value, *, depth=None)` | plain `dict`/`list`/scalar data |
| `to_json` | `(value, *, depth=None, compact=False)` | JSON text |

`to_jsonable` and `to_json` are re-exported by `sattline_parser`. Scalars, enums,
paths, and `SourceSpan` values are emitted in full; dataclasses and containers
recurse. `depth` counts composite levels, and at the limit a composite value
becomes a placeholder such as `"<ModuleDef>"` or `"<12 items>"` instead of
disappearing. `None`, the default, means no limit. A `WalkEvent` serialises with
its `parents` expanded, so serialise `event.node` when only the node matters.

Read nested modules from `submodules` as before. Within the same module's
ordered `sections`, each submodule entry is a zero-based index into that
list. This prevents nested bodies from doubling at each level. A standalone
section has no parent list and expands its children directly.

A literal is emitted as its plain number, because `IntLiteral` and `FloatLiteral`
are `int` and `float` subclasses. `span`, `clamped`, and `written` are model
attributes for source text and provenance and are deliberately absent from the
data view; read them on the model when the spelling matters. See
[ast.md](ast.md#serialization-and-pickling).

## Semantic fingerprint and node kinds

`sattline_parser.ast`, `sattline_parser.api`, and the top-level package expose
the canonical semantic fingerprint, the field-role query, and closed node
kinds. They are model facts and do not run validation or load the project
layer.

| Name | Export doors | Signature summary | Returns |
| --- | --- | --- | --- |
| `semantic_fingerprint` | `ast`, `api`, top-level | `(value)` | versioned tagged canonical semantic bytes |
| `SEMANTIC_FINGERPRINT_VERSION` | `ast`, `api`, top-level | integer | encoding version carried in every fingerprint header |
| `FieldRole` | `ast`, top-level | `StrEnum` of `SEMANTIC`, `PRESENTATION` | role of one model dataclass field |
| `field_role` | `ast`, top-level | `(owner, name)` where `owner` is a model dataclass class or instance | `FieldRole`; raises on an unclassified field |
| `ExpressionKind` | `ast`, top-level | `StrEnum` of every expression alternative | closed expression kind |
| `expression_kind` | `ast`, top-level | `(value)` | `ExpressionKind`; rejects non-expressions |
| `StatementKind` | `ast`, top-level | `StrEnum` of `ASSIGNMENT`, `FUNC_CALL_STMT`, `IF_STMT` | closed statement kind |
| `statement_kind` | `ast`, top-level | `(value)` | `StatementKind`; rejects non-statements |

`semantic_fingerprint` omits presentation fields, distinguishes booleans from
integers and integers from reals, keeps enum type and value, retains sequence
order, sorts sets and mappings canonically, and keeps dataclass class and field
identity. For example, formatting whitespace, comments, descriptions, spans,
header text, provenance, layout coordinates, and numeric literal spelling do
not change the bytes, while a changed initializer, datatype, modifier, name,
operator, or module section does. The encoding is versioned and is not persisted
into any cache. See [ast.md](ast.md#semantic-fingerprint-and-node-kinds).

`field_role` exposes the registry that classifies every model dataclass field as
`FieldRole.SEMANTIC` or `FieldRole.PRESENTATION`. A new model field fails until
it is classified, and the registry itself is checked by the test suite.
`expression_kind` and `statement_kind` map every model alternative to its
closed enum, with bool checked before int and comments treated as code items
rather than statements.

## AST types

`sattline_parser.ast` is the supported model surface. It re-exports every node,
clause payload, and tail type together with the traversal helpers:

| Name | Meaning |
| --- | --- |
| `BasePicture` | Root node |
| `HeaderInfo` | The quoted file header lines and change description on `BasePicture.header_info` |
| `SourceSpan` | Original-source range |
| `CoordPair`, `CoordBox` | `(x, y)` and `((x, y), (w, h))` coordinate type aliases |
| `IdentifierSegment`, `parse_identifier_segments` | Quoted-aware dotted identifier segments and their parser |
| `FrozenMapping` | Read-only mapping published by `sattline_parser.ast`; used for frozen model payloads and builtin tables |
| `tail_list`, `is_expression_tail` | Empty tail-list factory used as the default for tail fields, and the predicate for a computed expression tail |
| `ModuleHeader`, `ModuleDef`, `ModuleCode`, `SingleModule`, `FrameModule`, `ModuleTypeInstance`, `ModuleTypeDef`, `ModuleSection` | Module and layout nodes |
| `Sequence`, `Equation`, `SFCStep`, `SFCTransition`, `SFCTransitionSub`, `SFCAlternative`, `SFCParallel`, `SFCSubsequence`, `SFCFork`, `SFCCodeBlocks`, and `SFCBodyItem` | Code and SFC nodes |
| `Variable`, `DataType`, `ParameterMapping`, `MappingSource` | Declarations |
| `Assignment`, `FuncCallStmt`, `IfStmt`, `CodeComment`, `CodeItem`, `SLExpression`, `SLStmt`, `BinOp`, `BoolOp`, `Compare`, `NotOp`, `TernaryOp`, `UnaryOp`, `VarRef`, `FuncCall` | Statements, comments, expressions, and their unions |
| `GraphObject`, `InteractObject` | Graphics and interact AST nodes, visited by `walk` |
| `GraphicsBinding` | Project graphics value carried by `GraphicsModel.bindings`; not an AST node and never visited by `walk` |
| `GraphProperties`, `InteractProperties` | Typed property maps carried by graphics and interact nodes |
| `interactor_property_catalogue`, `find_interactor_property`, `typed_interactor_properties`, `InteractorPropertySpec`, `TypedInteractorProperty`, `InteractorPropertyKind` | The catalogue of interactor spellings the grammar accepts as generic flags and assignments |
| `PolygonPoint` | One polygon coordinate pair with the tails written after each value |
| `AssignClause`, `EnableClause`, `FlagClause`, `TailedClause`, `ColourSpec`, `PickButton`, `ScaleSelector`, `Alignment`, `InteractBodyEntry`, `ModuleArguments`, `ModuleInViewClause`, `ModuleMarker`, `NestedClipping`, `NestedClippingValue`, `ProcedureCall`, `ZoomLimits`, and the other clause payloads | Typed clause payloads and the interactor body union |
| `VarTail`, `LitStringTail`, `Tail` | Bound and computed tails |
| `walk` | `(node, *, prune=None, emit_leave=False)` yields one `WalkEvent` per AST node in pre-order |
| `NodeVisitor` | `visit_<ClassName>` and `leave_<ClassName>` dispatch with `generic_visit` |
| `WalkEvent` | `(node, relation, parents, field, indices, phase)` for one visit; `parents` is a sequence view expanded on access and costs O(depth) per read |
| `iter_child_nodes` | `(node)` yields `(relation, child)` pairs |
| `iter_literal_leaves` | `(node)` yields `LiteralLeaf(relation, field, indices, value)` for the literal values a node holds |

The top-level package keeps the root, span, expression, statement, and walker
names for short scripts, exports `SLTransformer`, and exposes `__version__`. The full model, including
module, SFC, graphics, declaration, clause, and tail types, is published by
`sattline_parser.ast`. The modules under `sattline_parser.models` are internal
implementation modules: the package imports from them, but they are not a
supported surface and their names may change with the model. Import through
`sattline_parser.ast`. See [ast.md](ast.md).

## Graphics

| Name | Signature summary | Returns |
| --- | --- | --- |
| `parse_graphics_text` | `(text)` | `GraphicsModel` |
| `parse_graphics_file` | `(path)` | `GraphicsModel` |
| `resolve_graphics_companion_path` | `(code_path, *, mode)` | `Path | None` |

These live in `sattline_parser.project` and are re-exported by
`sattline_parser`, not by `sattline_parser.api`.

`GraphicsModel.bindings` holds authoritative bindings read by the sequential
cursor reader; `GraphicsModel.inspection_bindings` holds independently scanned
candidates for inspection only. Display text and content after lost positioning
never become authoritative bindings, and project graphics references read only
authoritative bindings and parsed path rows.

## Distribution

| Name | Signature summary | Returns |
| --- | --- | --- |
| `parse_distribution_text` | `(text, *, version_family=None)` | `DistributionData` |
| `parse_distribution_file` | `(path, *, version_family=None)` | `DistributionData` |
| `parse_distribution_syntax` | `(text)` | `tuple[DistributionGroup, ...]` |
| `resolve_distribution_companion_path` | `(code_path, *, mode)` | `Path | None` |

These live in `sattline_parser.project` and are re-exported by
`sattline_parser`, not by `sattline_parser.api`. A companion is resolved beside
the body, never through the ordered root list.

## Fuzz tooling

The fuzz harness and Atheris targets live under the repository-local `fuzzing/`
package. They are not part of `sattline_parser` and are not shipped in the
wheel, and the top-level package does not re-export them. Import
`fuzzing.fuzz_harness` from a repository checkout. See [testing.md](testing.md).

## Project surface

`sattline_parser.project.__all__` is the public project layer:

| Group | Names |
| --- | --- |
| Loading | `SattLineProject` (including `from_programs`, `combine`, `load`, `load_many`, and `load_shallow`), `ProjectLoadSession`, `ProjectLoader`, `plan_project`, `ProjectPlan`, `PlannedArtifact`, `LoadStats`, `LoadStatsTracker`, `LoadedTarget`, `LoadedShallowTarget`, `ProjectResolution`, `ProjectUnresolvedFact`, `ShallowLoadResult`, `LoadMode`, `LoadValidation`, `FallbackPolicy`, `TargetLoadResult` |
| Models | `SattLineProgram`, `DependencyGraph`, `ProgramFormat`, `SidecarState` |
| Dependencies | `DependencyDeclarations`, `DependencyEntry`, `DependencyNameProblem`, `MAX_DEPENDENCY_NAME_BYTES`, `parse_dependency_text`, `read_dependency_declarations` |
| Resolution | `DefinitionNamespace`, `DefinitionResolver`, `DefinitionSelection`, `SelectionStatus`, `moduletype_resolver`, `datatype_resolver`, `resolve_program_key`, `lookup_dependencies_from_programs`, `dependency_entries_from_programs`, `dependency_entries_from_pairs` |
| Identity | `UnitIdentity`, `ArtifactIdentity` |
| Source proof | `SourceSnapshot`, `source_snapshot` |
| Snapshot keys | `SNAPSHOT_KEY_SCHEMA_VERSION`, `UNIT_LOAD_PROOF_SCHEMA_VERSION`, `UnitSnapshotKey`, `UnitAnalysisKey`, `UnitLoadProofKey`, `UnitInputProof`, `UnitInputProofEntry`, `CompanionProof`, `RevisionContextProof`, `LoadedUnitView`, `RegistryCompositionProof`, `RegistryViewCollision`, `LoadProofMode`, `ClosureSnapshotKey`, `ProjectSnapshotRevision`, `SidecarFingerprint`, `DependencyEdgesFingerprint`, `ExportFingerprint`, `ReferencedBoundaryFingerprint`, `DeclarationPrivacy`, `DeclarationSignature`, `DeclarationTrustState`, `ExportedDefinition`, `FieldSignature`, `FormalSignature`, `DependencyEdgeSignature`, `ModuleTypeUsageEdge`, `NameLookupEntry`, `NameLookupState`, `SnapshotProofState`, `TypeOwnerState`, `compute_unit_snapshot_key`, `compute_unit_analysis_key`, `compute_unit_load_proof_key`, `compute_unit_input_proof`, `compute_companion_proof`, `compute_revision_context_proof`, `compute_registry_composition_proof`, `compute_closure_snapshot_key`, `compute_project_snapshot_revision`, `compute_sidecar_fingerprint`, `compute_dependency_edges_fingerprint`, `compute_export_fingerprint`, `compute_referenced_boundary_fingerprint` |
| Unit analysis records | `UNIT_RECORD_SCHEMA_VERSION`, `UnitRecord`, `encode_unit_record`, `decode_unit_record`, `SEMANTIC_CACHE_VERSION`, `MAX_SEMANTIC_CACHE_ENTRIES`, `UnitSemanticCache` |
| Snapshot adapter | `SnapshotAdapter` |
| Index | `ProjectIndex`, `IndexFamily`, `TargetView`, `ResolvedDefinition`, `ResolvedReference`, `ResolvedCall`, `ResolvedAccess`, `AccessRole`, `AccessMode`, `CallArgumentFact`, `CallKind`, `ArgumentKind`, `UnresolvedReason`, `ReferenceOrigin`, `OrderedMergeEntry`, `OrderedMergeView`, `ModuleTree`, `ModuleNode`, `ModuleNodeKind`, `SymbolKind`, `invoked_moduletypes` |
| Instantiation | `ModuleInstantiationGraph`, `ModuleInstantiationNode`, `ModuleInstantiationEdge`, `ModuleInstantiationUnresolved`, `InstantiationNodeKind`, `InstantiationStatus` |
| Storage expansion | `DEFAULT_STORAGE_BUDGET`, `StorageBudget`, `StorageExpansion`, `StorageExpansionScope`, `ExpandedModuleInstance`, `ResolvedParameterBinding`, `StorageInstanceKind`, `StorageInstanceStatus`, `StorageInventory`, `StorageLocation`, `StorageUnresolvedFact`, `StorageUnresolvedReason` |
| Concrete instance scopes | `ConcreteInstanceScopes`, `ConcreteInstanceScope`, `InstanceScopeResolution`, `InstanceVariableResolution`, `InstanceBindingResolution`, `InstanceOccurrences`, `InstanceReferenceOccurrence`, `InstanceAssignmentOccurrence`, `InstanceCallOccurrence`, `InstanceOccurrence`, `instance_scopes` |
| Diagnostics | `LoadDiagnostic`, `LoadDiagnosticKind` |
| Errors | `ProjectLoadError`, `StructuralProjectError`, `DependencyCycleError`, `ModuleTypeCycleError`, `ArtifactLoadError`, `DependencyNotFoundError`, `DependencyParseError` |
| Discovery | `ProjectLookup`, `SourceIndex`, `RootInventory`, `InventoryFile`, `FileMetadata`, `NameCollision`, `classify_extension`, `CompanionIndex`, `ordered_lookup_bases`, `parse_search_path`, `read_dependency_names` |
| Formats | `ArtifactKind`, `body_mode`, `candidate_extensions`, `code_ext`, `code_ext_candidates`, `companion_extensions_for_code`, `deps_ext`, `deps_ext_candidates`, `deps_extensions_for_code`, `distribution_ext`, `distribution_ext_candidates`, `distribution_extensions_for_code`, `find_companion_beside`, `graphics_ext`, `graphics_ext_candidates`, `preferred_extension` |
| Graphics | `GraphicsModel`, `GraphicsBinding`, `GraphicsFieldBinding`, `GraphicsPayloadPosition`, `GraphicsPayloadPositionMap`, `GraphicsMessage`, `GraphicsHeader`, `GraphicsHeaderConsistency`, `GraphicsCompositeRecord`, `GraphicsHistoryGraphRecord`, `GraphicsHistoryCurve`, `GraphicsBarGraphRecord`, `GraphicsBarSubrecord`, `GraphicsBar`, `GraphicsAlarmListRecord`, `GraphicsStringSelectorRecord`, `GraphicsSelectorEntry`, `GraphicsSelectorDuplicate`, `GraphicsPictureDisplayRecord`, `GraphicsPictureEntry`, `GraphicsPictureTable`, `GraphicsPictureTarget`, `GraphicsPathRow`, `GraphicsRawLine`, `GraphicsRawRecord`, `GraphicsModulePath`, `GraphicsModulePathStep`, `GraphicsModulePathStepKind`, `GraphicsModuleEnvironment`, `GraphicsModuleNode`, `GraphicsModuleDependency`, `GraphicsModuleDependencyKind`, `GraphicsModulePathResolution`, `GraphicsModulePathStatus`, `GraphicsPathCandidate`, `GraphicsPathStepResult`, `GraphicsModulePathError`, `GraphicsCursor`, `CursorMark`, `GraphicsCursorError`, `GraphicsParseMode`, `GraphicsParseError`, `GRAPHICS_SELECTOR_EDITOR_LIMIT`, `MAX_GRAPHICS_COMPANION_BYTES`, `MAX_GRAPHICS_BINDING_TEXT_BYTES`, `parse_graphics_file`, `parse_graphics_text`, `parse_graphics_bindings_text`, `parse_graphics_literal_payload`, `parse_graphics_module_path`, `resolve_graphics_companion_path` |
| Semantic facts | `SemanticFacts`, `build_semantic_facts`, `SemanticCallRelationship`, `SemanticCallSite`, `SemanticRelationshipKind`, `SemanticUnitContext`, `InteractorEventPropertiesFact`, `InteractorEventPropertyFact`, `JournalFacts`, `JournalAction`, `JournalActionFact`, `JournalAssociation`, `JournalAssociationStatus`, `JournalCallLayoutFact`, `JournalChannelEffectFact`, `JournalChannelOperation`, `JournalDictionaryTagReason`, `JournalEffectFact`, `JournalEffectKind`, `JournalFilteredReadFact`, `JournalIdentity`, `JournalLayoutComparisonFact`, `JournalLayoutCompatibility`, `JournalLayoutComponent`, `JournalLayoutMismatch`, `JournalLayoutRole`, `JournalLayoutStatus`, `JournalRecordLayout`, `JournalTag`, `JournalTagFact`, `JournalTagIndexClassification`, `JournalTagIndexFact`, `JournalTagIndexState`, `EventFacts`, `EventConditionNameFact`, `EventConstraintKind`, `EventConstraintOutcome`, `EventDefinitionFact`, `EventFailureFact`, `EventFailureKind`, `EventGroupPresence`, `EventHiddenVariableAccess`, `EventMissingBehavior`, `EventNameIssue`, `EventObjectCallFact`, `EventObjectOperation`, `EventPendingTimeFilterMeaning`, `EventPendingTimeFilterStatusFact`, `EventPropertyRole`, `EventQueueLayoutComponent`, `EventQueueOutputLayoutFact`, `EventRegistrationFact`, `EventTimeFilterStatusEffectFact`, `EventTriggerAction`, `EventTriggerFact`, `EventValueConstraintFact`, `EventVariableAccessKind`, `EventVariableRegistration`, `EventVariableRole`, `EVENT_CONDITION_NAME_LIMIT_BYTES`, `EVENT_PENDING_TIME_FILTER_STATUS`, `EVENT_QUEUE_OUTPUT_LAYOUT`, `EVENT_TIME_FILTER_LIMIT_SECONDS`, `EVENT_TIME_FILTER_PENDING_STATUS`, `EVENT_TIME_FILTER_PENDING_STATUS_MEANING`, `JOURNAL_DICTIONARY_TAG`, `JOURNAL_TAG_KEY_BYTES`, `classify_event_condition_name`, `classify_journal_tag_index`, `compare_journal_layouts`, `event_condition_name_fact`, `journal_tag_identity` |
| Distribution | `DistributionData`, `DistributionTarget`, `DistributionTargetRole`, `DistributionVersionFamily`, `DistributionDownloadSetting`, `DistributionSystemKind`, `DistributionSection`, `DistributionSectionKind`, `DistributionGroup`, `DistributionScalar`, `DistributionFact`, `DistributionFactKind`, `DistributionMessage`, `DistributionParseError`, `MAX_DISTRIBUTION_COMPANION_BYTES`, `MAX_SYSTEM_NAME_BYTES`, `parse_distribution_file`, `parse_distribution_syntax`, `parse_distribution_text`, `resolve_distribution_companion_path` |
| Caches | `FileLookupCache`, `FileASTCache`, `FragmentASTCache`, `FragmentCacheState`, `FragmentIdentity`, `FragmentDecision`, `IncrementalParseResult`, `ASTCacheProfile`, `DecodeProfile`, `DecodeClassCost`, `SidecarDeclarationCache`, `ParserCacheStatus`, `parser_cache_status`, `CacheInfo`, `CacheDisabledReason`, `LOOKUP_CACHE_VERSION`, `FILE_AST_CACHE_VERSION`, `FRAGMENT_CACHE_VERSION`, `FRAGMENT_COORD_VERSION`, `MAX_FRAGMENT_CACHE_ENTRIES`, `DEFAULT_LOOKUP_CACHE_FLUSH_INTERVAL`, `declaration_identity`, `fragment_identity`, `build_fragment_state`, `parse_source_bytes_incremental` |
| Fact query | `FACT_FAMILIES`, `FactFamily`, `FactRow`, `FactQueryResult`, `FactQueryError`, `query_facts` |
| Project query | `ProjectQueryRequest`, `ProjectQueryRequestError`, `ProjectQueryError`, `ProjectQueryOutcome`, `ProjectQuerySession`, `parse_query_requests` |
| Structural search | `StructuralPattern`, `StructuralMatch`, `StructuralSearchResult`, `SequenceLength`, `SequenceItems`, `PatternSyntaxError`, `StructuralSearchError`, `parse_structural_pattern`, `search_structural`, `structural_node_catalog` |
| Module contract | `DEFAULT_UNRESOLVED_LIMIT`, `ModuleContract`, `ContractFormal`, `ContractVariable`, `ContractMapping`, `ContractChildInstance`, `ContractCall`, `ContractCallArgument`, `ContractBinding`, `ContractUnresolved`, `ContractUnresolvedGroup`, `ContractOutcomeCount`, `ContractSummary`, `ContractDirection`, `ContractAccessStatus`, `ContractQueryError`, `ContractOptionError`, `module_contract` |

`ProjectLoadSession(roots, mode, *, strict=True, cache_dir=None, lookup=None, companions=None, lookup_cache=None, ast_cache=None, semantic_cache=None, debug=None)` shares one ordered `ProjectLookup` and `SourceIndex`, one `CompanionIndex`, and optional `FileLookupCache`, `FileASTCache`, `FragmentASTCache`, and `UnitSemanticCache` handles across `SattLineProject.load`, `load_many`, `load_shallow`, and `ProjectLoader` calls in one run. The shared companion directory index persists across those loads until `invalidate()`. Those entry points also accept `session=`, `lookup=`, `companions=`, `lookup_cache=`, `ast_cache=`, and `semantic_cache=` directly; `session` cannot be combined with the direct handles or `cache_dir`, and `cache_dir` cannot be combined with injected cache handles. Injected handles enable caching without `cache_dir`, stay with their caller, are flushed but not closed, and leave the fragment cache unset; incremental fragment reuse therefore requires `cache_dir=`. A session created with `cache_dir=` owns the lookup, whole-file AST, fragment, and semantic cache handles; the fragment cache is created only when the whole-file AST cache is enabled, while the semantic cache is created independently of AST and fragment enablement. The semantic cache handle is driven by `ProjectLoader.resolve` and `ProjectLoader.resolve_many` through the pre-ProjectIndex declaration revision inventory consumer after assembly and before validation; `resolve_shallow` and `plan_project` bypass semantic reuse entirely and their counters stay zero. With no `cache_dir` and no injected semantic handle the semantic cache is bypassed; an injected `enabled=False` handle is an explicit bypass that never touches disk. Semantic enablement is separate from `CacheInfo`, which describes the lookup and AST caches only. `close()` is idempotent, flushes the lookup cache, closes owned handles including an owned semantic cache handle, suppresses flush or close failures while attempting every cleanup step, and a closed session rejects further use with `RuntimeError`; `invalidate()` clears cached root and companion directory listings after a workspace edit and never clears persistent cache entries including semantic cache entries. `session.lookup` is reusable for dependency path queries between loads. One session is single-threaded; callers serialize use, while an internally synchronized read-only `FileASTCache` or `FragmentASTCache` handle may be shared with background threads or workers for reads. See [project.md](project.md#shared-load-session-and-injectable-handles).

`parser_cache_status(cache_dir)` returns a read-only `ParserCacheStatus` for the per-file AST cache with `enabled`, `disabled_reason`, `identity_digest`, `entry_count`, `cache_root`, `cache_dir`, `identity_matches`, and `cache_version`. It reuses the same private-directory proof, identity digest, and cache version as `FileASTCache`, reports `cache_dir=None` as `NOT_CONFIGURED`, and never creates directories, writes or rewrites the identity marker, prunes, or touches entries. See [project.md](project.md#read-only-cache-status). `FileASTCache.profile_entries(repeats=1, validate=False)` returns a read-only `ASTCacheProfile` with `entries`, `skipped_entries`, `entry_bytes`, `payload_bytes`, and a `DecodeProfile` of `DecodeClassCost(name, count, exclusive_seconds)` rows. It verifies each signed entry through the validated directory handle, counts malformed or truncated entries as skipped, and never mutates cache entries. See [project.md](project.md#ast-cache-cost-profile).

`SourceSnapshot` carries a loaded artifact's `path`, `size`, `mtime_ns`, `ctime_ns`, and exact byte `sha256`; `source_snapshot(path, raw_bytes=None)` builds that proof or returns `None` for a missing or unreadable path, always hashing the bytes on every platform. Both are re-exported lazily by the top-level package. `SattLineProject.source_snapshots`, `ProjectLoader.source_snapshots`, `LoadedTarget.source_snapshots`, `LoadedShallowTarget.source_snapshots`, `ShallowLoadResult.source_snapshots`, `TargetLoadResult.source_snapshots`, and `ProjectSession.source_snapshots` expose the load-time proof for code bodies, dependency sidecars, graphics companions, and distribution companions whose contents were read. `ProjectSession` seeds its freshness snapshots from the project proof, `combine` merges source proofs, and `from_programs` has no load proof. The parser keeps no process-local source digest memo; a consumer keeps its own bounded manifest digest memo for non-source inputs and uses parser proof for source artifacts. See [project.md](project.md#load-source-proof).

`project/snapshot_keys.py` adds pure deterministic snapshot revision and key models. Every digest is a canonical domain-separated SHA-256 over explicit JSON inputs. Paths, inodes, and object IDs are excluded; unit identity uses language identity and exact content proofs. `compute_unit_snapshot_key` builds a `UnitSnapshotKey` from an exact `SourceSnapshot` proof plus sidecar, dependency-edge, and export fingerprints. `compute_unit_analysis_key` pairs one `UnitSnapshotKey` with the exact `ReferencedBoundaryFingerprint` used to analyze it, producing a `UnitAnalysisKey` whose `usable` property is false when the boundary reports missing or untrusted definitions and whose `digest` is the canonical persistent-record key. `compute_closure_snapshot_key` builds a `ClosureSnapshotKey` over sorted unit keys and module type usage edges after callers resolve every input to its canonical planned identity. `compute_project_snapshot_revision` builds a `ProjectSnapshotRevision` carrying a closure key and a target unit set in that same canonical identity space, defaulting to `SnapshotProofState.UNPROVEN` until every required proof is present. `compute_referenced_boundary_fingerprint` selects only definitions used by references or name lookup and reports missing and untrusted signatures through `missing_definition_keys` and `untrusted_definition_keys`. `DeclarationSignature` defaults to `DeclarationTrustState.UNTRUSTED` and `DeclarationPrivacy.UNKNOWN`, records explicit fallback reasons, and rejects duplicate field or formal ordinals. `contract_complete` requires known privacy and known `TypeOwnerState` values for every field and formal; unknown owners block trust, and no unsupported formal direction is invented. Ordered inputs keep their meaning; set-like inputs are sorted before hashing. All keys carry `SNAPSHOT_KEY_SCHEMA_VERSION` = 3. See [project.md](project.md#snapshot-keys).

`project/snapshot_keys.py` also adds the cheap pre-`ProjectIndex` load proof under `UNIT_LOAD_PROOF_SCHEMA_VERSION` = 1 with its own `unit-load-proof` digest domain. `UnitLoadProofKey` covers the canonical unit identity after alias resolution, exact own source SHA-256, sidecar and resolved dependency-edge fingerprints with lookup order, explicit graphics and distribution `CompanionProof` presence and content proofs, `LoadProofMode`, strict and companion load flags, `RevisionContextProof` identity inputs, and `RegistryCompositionProof` view and collision facts. `compute_unit_load_proof_key` builds one key from exact proof inputs; a missing source proof or companion proof fails closed with `ValueError`, and companion flag validation rejects a loaded companion without a content proof. `compute_companion_proof(snapshot, *, present)` never derives absence from a missing snapshot; presence is explicit and caller-attested, not independent proof of absence, so the loader adapter must establish it from resolved artifact data. `compute_revision_context_proof` keeps only folded identity inputs, dropping display spellings and file provenance for later exact metadata comparison. `compute_registry_composition_proof` scopes collisions to groups containing the proven unit, so unrelated loaded-set additions leave existing keys unchanged. `UnitInputProof` and `compute_unit_input_proof` map canonical unit keys to full load-proof digests with deduplication and conflict rejection. Source paths, filesystem identities, object IDs, and display spellings stay out of every digest. These pure models are now consumed by the version 3 record codec and semantic cache store; no loader adapter computes load proofs during a load yet. Existing `UnitSnapshotKey` and `UnitAnalysisKey` inputs use snapshot schema version 3. See [project.md](project.md#unit-load-proof-keys).

`project/unit_records.py` adds the strict versioned JSON codec for persisted unit analysis records at `UNIT_RECORD_SCHEMA_VERSION` = 3, and `project/semantic_cache.py` adds `UnitSemanticCache`, a parser-owned signed semantic cache for version 3 unit records at `SEMANTIC_CACHE_VERSION` = 2 with envelope magic `SATTLINE-PARSER-SEMANTIC-V2`. Both modules are re-exported by `sattline_parser.project`. A version 3 `UnitRecord` pairs a load-proof key digest with the exact source proof, the full revision unit context including display metadata, the current input-proof mapping, an optional advisory analysis key digest, and the full declaration revision inventory; no key graph is serialized. `encode_unit_record(proof_key, source, context, input_proof, analysis_key_digest, inventory)` validates the source SHA-256, folded context identity, input-proof schema version and own unit digest, and advisory digest shape, then validates the finished payload through `decode_unit_record` before returning. `decode_unit_record` is strict at every nesting level: unknown keys, missing required keys, duplicate input-proof entries, malformed spans and occurrence data, context inconsistencies, and schema version mismatches raise `JsonShapeError`, never yielding a partial record. Version 2 payloads are discarded with no compatibility shim. The advisory `analysis_key_digest` may be null for a pre-validation save and is never a serving gate. `UnitSemanticCache` stores one signed record per `UnitLoadProofKey` under `<cache_dir>/semantic`; entry names are the parser identity prefix plus `proof_key.digest`. The signed header records the cache version, record schema version, load proof schema version, proof key digest, input-proof digest, source path, and source SHA-256. A load verifies current proofs against the proof key first, then requires exact source path and SHA-256, exact full `RevisionUnitContext` equality including display metadata, and exact `UnitInputProof` equality. A same-path, well-formed entry with different current inputs increments `stale_candidates`; cross-path and source-proof mismatches are ordinary misses, and corruption and version mismatches keep their own counters. The cache, record, load-proof, and snapshot-key schema versions all join the identity, so a schema bump makes older entries unreachable by name. Entries with older record schemas are unreachable by name and rejected by header validation. Loads are fail-closed: a disabled handle, a proof mismatch, a missing entry, or any validation failure returns `None`. A read-only handle never creates a directory or key, writes, touches, or prunes; a disabled handle skips reads and writes entirely. Writes are best effort and atomic, returning `False` on any failure. The semantic cache handle is forwarded through `ProjectLoadSession`, `ProjectLoader`, `SattLineProject.load`, `load_shallow`, `load_many`, and `plan_project`. `ProjectLoader.resolve` and `ProjectLoader.resolve_many` drive it through the pre-ProjectIndex declaration revision inventory consumer after assembly and before validation, reusing or deriving `DeclarationRevisionInventory` values without building a `ProjectIndex`; `resolve_shallow` and `plan_project` bypass semantic reuse entirely. In a batch resolve the consumer runs once over the union registry before per-target validation, and each `LoadedTarget` carries only its own closure's inventories keyed by target-local public view keys. The per-load semantic counters in `LoadStats` report the handle's activity as deltas over the shared handle. `ProjectLoader.declaration_revision_inventories` exposes the union-view result as an immutable mapping from public view key to inventory. `SattLineProject.load` and `load_many` attach these to each project as a read-only `declaration_revision_inventories` property, and `declaration_revision_inventory(unit)` answers one unit's recording; the accessor resolves names like `get`, requires the exact held program object for a `SattLineProgram` argument (a foreign program sharing a name records nothing), and performs no disk freshness check. The mapping is empty for `from_programs`, `combine`, `load_shallow`, and loads with no semantic cache or a disabled handle. `project_declaration_revisions` still performs its full source proof on every call and reuses a recording only when the resolved context exactly equals the recorded context. See [project.md](project.md#unit-analysis-records) and [project.md](project.md#semantic-cache).

`SnapshotAdapter(project)` builds the pure snapshot key inputs from one loaded `SattLineProject`; construct it once per project and call per unit. `canonical_unit_key(unit)` returns the canonical folded language identity after alias resolution. `dependency_edges_and_order(unit)` returns resolved direct dependency edges and lookup order as canonical unit keys. `sidecar_fingerprint(unit)` hashes the unit's dependency declarations. `revision_inventory(unit)` returns the source-proven declaration revision inventory. `exported_definitions(unit)` returns the unit's own record and module-type declaration signatures with source-order ordinals, datecodes, privacy, field and formal type owners, fallback reasons, and trust state. `referenced_boundary(unit)` hashes only the definitions the unit's resolved references and merge-view name lookup actually use, keeping shadowed alternatives in `candidate_keys`; own-unit non-exported targets are covered by the source hash, while unrepresentable external targets remain explicitly missing. `unit_snapshot_key(unit)` and `unit_analysis_key(unit)` build the corresponding snapshot keys. `unit_datecode_digest(unit)` returns a SHA-256 over the sorted `(identity_key, effective_datecode)` pairs of every datecode-carrying declaration revision in the unit, or `None` when any such revision is not `trusted_for_reuse`; revisions with `DatecodePresence.NOT_APPLICABLE` (module instances) are skipped. `boundary_datecode_digest(unit)` returns a SHA-256 over the sorted `(definition_key, effective_datecode)` pairs of every visible exported definition from dependency units, or `None` when any such definition is not `trusted_for_reuse`; own-unit definitions are excluded. Both datecode digests fail closed and callers must treat `None` as "cache bypass". Every method that needs source proof fails closed with `StaleProjectError` when the recorded snapshot is missing, unreadable, or stale, and `exported_definitions` also fails closed when an index definition, revision fact, and AST node cannot be joined by source span. Unavailable data stays explicit `UNKNOWN`; `NOT_APPLICABLE` appears only where the language has no marker (only module type definitions carry `PUBLIC` or `PRIVATE`). Type owners resolve only through the `DATATYPE` namespace in the index ordered merge view: the requester's own records first, then direct dependencies in lookup order; module types are not field or formal datatype owners, `PRIVATE_` adds no visibility skip, and a transitively reachable type stays `UNKNOWN`. `TRUSTED` requires both revision checks and contract checks to pass. No loader wiring or persistent index serialization uses this adapter yet. See [project.md](project.md#snapshot-adapter).

`SattLineProject.load_stats` returns a typed `LoadStats` snapshot with `root_listings`, `files_stat_ed`, `sidecar_reads`, `bytes_read`, `bytes_hashed`, `ast_hits`, `ast_misses`, `ast_saves`, `lookup_hits`, `lookup_misses`, `lookup_queries`, `lookup_remembered`, `semantic_hits`, `semantic_misses`, `semantic_saves`, `semantic_corrupt_records`, `semantic_version_mismatches`, `semantic_stale_candidates`, `discovery_seconds`, `parse_seconds`, `ast_read_seconds`, `ast_signature_seconds`, `decode_seconds`, `ast_save_seconds`, `freeze_seconds`, `copy_freeze_seconds`, `assembly_seconds`, and `validation_seconds`. `bytes_read` and `bytes_hashed` include companion contents read and hashed for source proof. The six semantic counters report one load's activity against a shared `UnitSemanticCache` handle as deltas over its lifetime counters, the same way the lookup counters work. `ProjectLoader.resolve` and `ProjectLoader.resolve_many` drive the handle through the declaration revision inventory consumer, so a cold resolve reports misses and saves and a warm resolve reports hits; `resolve_shallow` and `plan_project` bypass semantic reuse and their counters stay zero. `ProjectLoader.load_stats`, `LoadedTarget.load_stats`, `LoadedShallowTarget.load_stats`, and `ShallowLoadResult.load_stats` expose the same value. `LoadStatsTracker` is the mutable accumulator accepted by `ProjectLoadSession.bind_load`, `ProjectLookup.bind_stats`, `SourceIndex.bind_stats`, `CompanionIndex.begin_load`, and `FileASTCache.bind_stats`; ordinary callers consume `LoadStats`. Shared-session cache counters are per-load deltas. See [project.md](project.md#load-stats).

`SourceIndex.inventory()`, `ProjectLookup.inventory()`, and `ProjectLoadSession.inventory()` return a read-only `RootInventory` with every regular file directly under the effective roots, `FileMetadata` stat values, extension classification through `classify_extension`, `UnitIdentity`, unit-name validity, and deterministic `NameCollision` entries. Building an inventory validates roots like a load, never opens a file, and never repeats a root directory scan; late files and their collisions appear after `invalidate()`. `SidecarDeclarationCache` (`session.sidecar_cache`) validates sidecar declarations against current stat metadata on every `read(path)`, exposes cumulative `hits` and `misses`, and enumerates configured-workspace sidecar `InventoryFile` values through `workspace_sidecars()` for reverse-consumer discovery without another `iterdir` pass; `session.invalidate()` clears cached declarations with the root and companion listings.

`plan_project(roots, mode, targets=None, *, strict=True, session=None, lookup=None, companions=None, lookup_cache=None, semantic_cache=None, debug=None)` and `ProjectLoadSession.plan_project(targets)` return a `ProjectPlan` without parsing source bodies or companion contents. A `ProjectPlan` carries post-order `artifacts` (`PlannedArtifact` values with resolved code, sidecar, graphics, and distribution paths, `ProgramFormat`, sidecar state and declarations, and resolved dependency plan keys), `targets`, `diagnostics`, `load_stats`, `closure`, `dependency_edges`, and `artifact(key)`. Planning raises the same discovery `ProjectLoadError` subclasses and default-discovery `TargetDiscoveryError` as `SattLineProject.load`, while malformed body or companion contents are left for a later load. The plan accepts an optional `semantic_cache=` handle that is forwarded to the temporary or supplied session; planning bypasses semantic reuse and its semantic counters stay zero. See [project.md](project.md#root-inventory-discovery-plan-and-sidecar-cache).

`query_facts(project, family, *, unit=None, module=None, name=None, instance=None, formal=None, unresolved_only=False, limit=None, budget=None)` projects one policy-free fact family from a loaded `SattLineProject` or `ProjectIndex`. `FactFamily` names `storage-inventory`, `semantic-facts`, `journal-facts`, `event-facts`, `call-arguments`, and `parameter-bindings`. Each `FactRow` carries common ownership and source fields, family-specific values, and a shared `ResolutionOutcome` when the fact has a resolution status. `FactRow.to_json(fields=...)` projects optional family fields while keeping common identity fields. `FactQueryResult` carries `family`, `rows`, `budget_exhausted`, `limit`, `limit_truncated`, `filter_matched`, `truncated`, `empty_reason`, and `expansion_required`; it exposes `metadata_fields()`, `kind_counts()`, `outcome_counts()`, and `summary()`. `module` accepts a module path prefix or module-type name and matches module paths, instance paths, and enclosing module-type names; unknown families, units, instances, formals, or module selectors raise `FactQueryError`, and an exact known module or module type with no matching family row explains the path shape. Valid no-match filters return an empty `FactQueryResult`. Limits stop row generation early and report `limit_truncated`; the query uses lightweight unit metadata without eagerly building definitions.

`instance_scopes(subject, *, unit=None, budget=None, scope=None)` builds a read-only `ConcreteInstanceScopes` view over a loaded `SattLineProject`, `ProjectIndex`, or parser-built `StorageExpansion`; `ProjectIndex.instance_scopes` and `SattLineProject.instance_scopes` reach the same view. `ConcreteInstanceScopes.scopes` lists resolved concrete instances in expansion order, `scope_at(path)` resolves one instance path with a shared outcome, `resolve_variable` and `resolve_global` resolve a reference to its declaration identity, effective storage identity, field path, datatype, mapping provenance, owning unit, and display and module paths, and `resolve_mapping` resolves a formal binding with the written mapping source, including `GLOBAL` and literal text. `ConcreteInstanceScope` exposes the concrete lexical scope, parameters, declarations, mappings, record graph, and parameter bindings for one instance. `occurrences(instance_path=None, *, unit=None)` returns ordered `InstanceOccurrences` over expanded code blocks for references, assignments, and calls; each occurrence carries its concrete instance path and concrete scope resolution and no policy or finding fields. Default wrappers and expansions are cached for the owning index lifetime and are never shared across projects; an explicit budget builds a fresh expansion and wrapper, and a direct expansion must be parser-built, accepts no `unit`, `budget`, or `scope` arguments, and rejects manually assembled expansions without runtime scope data with `ValueError`.

`module_contract(project, *, unit, module_path=None, instance_path=None, formal=None, budget=None, unresolved_limit=None, unresolved_all=False, show_unresolved=False, unresolved_group_by="reason", summary=False)` summarizes one module definition or concrete expanded instance. `module_path` accepts a module path prefix or module-type/definition name; `instance_path` accepts a concrete expanded instance path. Storage expansion is scoped to the selected subject: ancestor paths are non-budgeted support context, depth is relative to the subject, and `budget_exhausted` reports subject-only exhaustion. The result contains formals and their access/direction evidence, declared variables, resolved/unresolved/extra mappings, child-instance effects mapped to caller storage, instance-aware calls, explicit unresolved facts, `unresolved_total`, `unresolved_truncated`, `unresolved_summary`, and a `ContractSummary` with outcome counts by kind and reason, unresolved shown and total counts, and budget state. Unresolved detail defaults to `DEFAULT_UNRESOLVED_LIMIT` (10); `summary=True` omits detailed rows unless `show_unresolved=True`, `unresolved_all=True`, or an explicit `unresolved_limit` keeps them. `ContractQueryError` reports an unknown subject; `ContractOptionError` reports invalid selector combinations.

`parse_structural_pattern(text)` parses a conservative JSON structural pattern with only `node` and `fields` keys. Supported field constraints are exact JSON scalars, nested node patterns, `{"length": N}`, and `{"items": [...]}`. Unsupported constructs raise `PatternSyntaxError`; `structural_node_catalog()` returns the supported node kinds and field names. `search_structural(project, pattern, *, unit=None, module=None, name=None, limit=None, resolve=True)` walks loaded ASTs through `walk` and returns `StructuralSearchResult` matches with ownership, source location, path, span, pattern evidence, and shared resolution outcomes where applicable. `module` accepts a module path prefix or module-type name and rejects an unmatched selector; `resolve=False` skips resolution evidence and builds no project index. The resolved project index is built only when a matched pattern kind needs resolution evidence. Search never matches formatted source text.

`ProjectQueryRequest` validates one project query request (`what`, `target`, `module`, `name`, `limit`), and `parse_query_requests(text)` parses newline-delimited JSON request objects. `ProjectQuerySession(project)` holds one loaded project and its single resolved index, exposing `query(request)` returning projected rows, `execute(request)` returning `ProjectQueryOutcome` with either rows or a `ProjectQueryError`, and `execute_many(requests)` for batch execution. Project queries use the shared module path and module-type selector rules, match declared and instance paths where relevant, and reject unknown or unmatched selectors explicitly.

`DistributionData` keeps every section, repeated section, unknown section,
version declaration, and owner declaration. It exposes `version`, `versions`,
`sections`, `source_code_systems`, `executing_systems`, `owner_declarations`,
`owners`, `owner_names`, `has_multiple_owners`, `unknown_sections`,
`version_family`, `facts`, `messages`, and the derived
`has_executing_system`. Each `DistributionTarget` keeps written and effective
download values separately. `SattLineProgram.has_executing_system` adds the
missing case: `None` when no companion was found. `DistributionParseError` is a
`ValueError` raised by the parser, not a `ProjectLoadError`; the loader wraps it
in `ArtifactLoadError` or `DependencyParseError`. See
[project.md](project.md#distribution-companion).

`SattLineProject.load_shallow(roots, mode, target, ...)` returns a
`ShallowLoadResult` with `complete=False`, `partial=True`, `resolution=SHALLOW`,
the resolved subset, and `ProjectUnresolvedFact` rows for dependencies beyond
the direct frontier. Each unresolved fact carries ownership, span, and a shared
`ResolutionOutcome` with the `CLOSURE_GAP` reason. Normal `load` and `load_many`
remain complete/all-or-nothing or per-target formal contracts.

`SattLineProgram.dependency_declarations` is a `DependencyDeclarations` carrying
every raw sidecar entry and the effective lookup order. Each `DependencyEntry`
exposes raw line text, its source span, the extracted logical name, the decoded
effective name, the delivered name after the 100-byte native destination limit,
duplicate occurrences, and normalization facts. Blank and space-only lines are
ignored, ordinary spaces are trimmed, known path prefixes for `:`, `/`, `\`,
and `%LIBS%` are removed before lookup while preserving original and extracted
values, and unrecognised legacy separators are not guessed. A line over 100
bytes is truncated on reading while the original text is preserved and the
delivered name is reported. The effective list keeps one entry per folded name
at its first position, a repeated name does not move that position, and lookup
reads the list in reverse. `parse_dependency_text` builds this model from
sidecar text. `DefinitionResolver` selects definitions from a requester unit,
name, namespace, and effective list. It checks an optional system root, the
requester's own declaration, then ordered external units, returning a
`DefinitionSelection` with `SelectionStatus` `FOUND`, `MISSING`, or `PRIVATE`
when a caller supplies a privacy predicate, the definition, the owning unit key,
and the supplying dependency entry. Multiple dependencies never raise an
ambiguity error. `moduletype_resolver` and `datatype_resolver` build the shared
resolvers; the module-type resolver records the `PRIVATE_` marker as metadata
without filtering selection; `lookup_dependencies_from_programs` derives
effective direct dependency keys in lookup order; `resolve_program_key`
resolves a spelling to the caller's key space. See
[project.md](project.md#dependencies-and-direct-visibility).

`ProjectLoadError` and its subclasses expose `program`, `dependency`, `path`,
and `source_line`. `path` is the artifact the failure is about, and
`source_line` is the failing line's text, bounded, when the raise site could
produce it. A body parse failure keeps the parser exception as `__cause__`, so
the `PARSE_FAILURES` contract and `describe_parse_error` apply to it. See
[project.md](project.md#load-failures).

`parse_graphics_file` raises `GraphicsParseError` (a `ValueError`) when a
companion exceeds `MAX_GRAPHICS_COMPANION_BYTES` (4 MiB). Both names are exported
from `sattline_parser.project`, so a caller can catch the refusal and check the
limit without importing an internal module; a companion at or under the limit
still reports its structural problems as `GraphicsMessage` values.

`SattLineProject.index` is a resolved `ProjectIndex` built once from the
immutable snapshot. Definitions are `ResolvedDefinition` values with a stable
declaration key, owner, namespace, kind, effective datatype, module and display
paths, field path, file and library, source, span, initializer, and modifiers.
References are `ResolvedReference` values with source identity, line, column,
length, text, state suffix, module context, and a target key or typed
`UnresolvedReason`. Calls are `ResolvedCall` values with the selected target,
resolved builtin signature, call kind, source location, module path, origin, and
argument facts. See [project.md](project.md#resolved-introspection).

`invoked_moduletypes(programs, targets, *, lookup_dependencies=None, resolver=None)`
is the reachability walk the loader uses to scope dependency validation. Its
keys are the mapping keys the caller supplied: the loader passes its plan-key
registry, while a caller that passes `SattLineProject.programs()` gets folded
unit-name keys. Its values are module-type names folded with `fold_identifier`.
`lookup_dependencies` maps each program key to its effective direct dependency
keys in lookup order; when omitted, the default derives them from each
program's dependency declarations. `resolver` lets the loader share the
`DefinitionResolver` it uses for validation and cycle analysis. Every reference
is selected through the ordered direct resolver: optional system root,
referencing unit, then its effective direct dependency list in lookup order.
`SattLineProject.invoked_moduletypes(targets=None)` runs the same walk over the
project's own view keys, so a consumer does not have to rebuild that key space.
It follows resolved dependency edges, including an alias spelling, through the
same direct lookup mapping, and every selected target appears in the result
with an empty set when it reaches no module types.

`ProjectIndex` queries definitions by name, suffix, or source position,
references by target key or position, and calls by name or file. Position
queries accept a library-qualified file key and return original-source spans.
Results sort by unit key and source offset, then the stable declaration key.
Suffix matching uses a folded reverse suffix index with cached exact query
results, and position lookup uses sorted per-source location indexes with line
bisection. Query methods accept optional `unit` and positive `limit` filters:
unit selection builds only that unit's contexts and the dependency contexts
resolution needs, while limit, kind, role, and name filters apply before
returning the sorted prefix. Reference, call, and access collection uses only
the selected units and preserves unresolved entries, deduplication, canonical
order, and call signature data. Unit-scoped accessors and
`ensure_family(family, unit=...)` build only the contexts needed for the
selected unit and its dependency closure instead of every loaded unit, and
`ProjectIndex.programs_by_unit()` returns a read-only
lightweight unit catalog without building a definitions or references family.
`type_graph(unit)` returns the public owner-aware `RecordGraph` described in
[Shared record graph and leaf expansion](#shared-record-graph-and-leaf-expansion).
`target_view(unit)`
returns a `TargetView` implementing the target-view protocol and
exposing `visible_definitions`; `ordered_merge_view(unit)` returns an
`OrderedMergeView` over the target and its effective direct dependencies while
`loading_closure(unit)` keeps the transitive loading closure separate.
`module_tree(unit)` returns a `ModuleTree` of root, nested modules, definitions,
instances, full paths, kinds, origins, and synthetic `TypeDef:<name>` segments.
`ProjectIndex.definitions_of`, `usages_of`, and `defined_names` accept an
optional `kind=SymbolKind` filter. Builtin record fields reached from a
reference resolve to stable builtin-field `ResolvedDefinition` values.
The `PRIVATE_` declaration marker is preserved as metadata and does not exclude
a definition from visible or merged views. See
[project.md](project.md#target-view-and-ordered-merge) and
[project.md](project.md#module-tree).

`ResolvedCall.instance_path` names the concrete module invocation path for a
call specialized through a module-type mapping. `ProjectIndex.instance_calls`
and `SemanticFacts.instance_calls` expose the instance-aware semantic view;
journal and event facts use the specialized calls instead of unbound module-type
formals. `ProjectIndex.storage_inventory` returns `StorageInventory` with
`ExpandedModuleInstance`, unique `StorageLocation` leaves, and
`StorageUnresolvedFact` gaps; `storage_inventory_for(unit)`,
`expanded_module_instances(unit)`, `storage_locations(unit)`, and
`unresolved_storage(unit)` filter or enumerate those facts.
`ProjectIndex.storage_expansion(unit=None, budget=None, scope=None)` accepts a
`StorageExpansionScope` with subject `paths`, or a `moduletype_key` and
`relative_path` for one module-type definition; support ancestors expand as
context without spending the subject budget.
`JournalIdentity` and `JournalAssociation` expose how journal calls associate
by journal node and name, channel storage, and tag. See
[project.md](project.md#instance-aware-semantic-facts-and-expanded-storage) and
[project.md](project.md#journal-identity-event-storage-and-assignment-control-flow).

`SattLineProgram.identity` is the unit's `UnitIdentity` and
`SattLineProgram.artifact_identity` is the `ArtifactIdentity | None` of its
resolved body (`None` when the program has no source path).
`SattLineProject.identity_of(name)` answers with the language identity of
the unit a name designates. Use these, or `UnitIdentity.of`, for unit-name
comparison. `str.casefold()` is only a project view key and is not the language
identity table.

`parse_distribution_file`, `parse_distribution_syntax`,
`parse_distribution_text`, and `resolve_distribution_companion_path` are also
re-exported by the top-level package, like their graphics counterparts.

See [project.md](project.md) for behaviour.

## Builtins surface

`sattline_parser.builtins.__all__` is the public language-facts surface:

| Group | Names |
| --- | --- |
| Functions | `BUILTIN_FUNCTIONS`, `BUILTIN_ALIASES`, `CATALOGUE_META`, `CATALOGUE_AVAILABILITY`, `BuiltinFunction`, `BuiltinParameter`, `BuiltinReturnRule`, `BuiltinAvailability`, `BuiltinNameResolution`, `BuiltinNameStatus`, `BuiltinKind`, `BuiltinDirection`, `BuiltinSorting`, `BuiltinOwnership`, `BuiltinArgumentEffect`, `BuiltinCollectionRole`, `classify_builtin_call`, `get_function_signature`, `is_builtin_function` |
| Strings | `CORE_STRING_OPERATIONS`, `get_string_operation`, `StringValue`, `StringOperationOutcome`, `StringOperationSpec`, `StringOperationArgument`, `StringOperationKind`, `StringArgumentEffect`, `StringStatusEffect`, `STRING_CAPACITIES`, `string_capacity`, `STRING_STATUS_SUCCESS`, `STRING_STATUS_INVALID`, `STRING_STATUS_RANGE`, `STRING_STATUS_TRUNCATED` |
| Records | `BUILTIN_RECORD_SPECS`, `BUILTIN_DECLARED_DATATYPE_NAMES`, `FIELDLESS_BUILTIN_RECORD_NAMES`, `OPAQUE_BUILTIN_RECORD_NAMES`, `BuiltinFieldSpec` |

See [builtins.md](builtins.md) for the catalogue and its provenance rules.

## Versioning

Releases use calendar versioning (`YYYY.M.N`). The version orders releases; it
does not encode semantic-version compatibility.

Within the supported surface:

- A breaking change is marked in the changelog and lands in the release that
  makes it. There is no deprecation window and no compatibility shim.
- A superseded field, alias, or name is removed in the release that replaces it,
  so read the changelog before upgrading across a breaking entry.
- Adding a dataclass field is not breaking.
- Removing or renaming a field is breaking.

## Examples

```python
from pathlib import Path

from sattline_parser import parse_and_validate, parse_source_file
from sattline_parser.api import load_source_text

path = Path("program.s")
base_picture = parse_source_file(path)
print(base_picture.program_name)

source_text = load_source_text(path)
base_picture, diagnostics = parse_and_validate(source_text)
for diagnostic in diagnostics:
    print(diagnostic.code, diagnostic.message, diagnostic.span)
```

```python
from pathlib import Path

from sattline_parser.project import LoadMode, SattLineProject

project = SattLineProject.load(
    roots=[Path("programs"), Path("libs")],
    mode=LoadMode.DRAFT,
    targets=["MyProgram"],
    cache_dir=None,
    workers=1,
)
program = project.get("MyProgram")
print(program.name, len(program.dependencies))
print(project.cache_info)
```

A `ProjectLoadSession` reuses one lookup, companion index, and cache handle set
across several loads and owns the handles it creates:

```python
from pathlib import Path

from sattline_parser.project import LoadMode, ProjectLoadSession, SattLineProject

with ProjectLoadSession([Path("programs"), Path("libs")], LoadMode.DRAFT, cache_dir=Path(".cache")) as session:
    first = SattLineProject.load([Path("programs"), Path("libs")], LoadMode.DRAFT, ["A"], session=session)
    second = SattLineProject.load([Path("programs"), Path("libs")], LoadMode.DRAFT, ["B"], session=session)
    print(first.load_stats, second.cache_info)
```

`combine` builds one snapshot from already loaded projects without copying their frozen ASTs.

`load` is all or nothing. For independent consumers, `load_many` returns one
`TargetLoadResult` per target, so a failed consumer does not discard the
successful ones. It accepts the same `load_graphics` and `load_distribution`
companion options as `load`:

```python
from pathlib import Path

from sattline_parser.project import LoadMode, SattLineProject

results = SattLineProject.load_many(
    roots=[Path("programs"), Path("libs")],
    mode=LoadMode.DRAFT,
    targets=["ConsumerA", "ConsumerB", "ConsumerC"],
)
for target, result in results.items():
    if result.ok:
        print(target, len(result.project.programs()), result.project.cache_info)
    else:
        print(target, result.error)
```

`roots` is the loading path in search order. It holds one library per name: a
root whose directory name repeats an earlier root is shadowed and contributes
nothing. A later root with a different name still takes part, and an earlier
root wins when both hold a unit of the same name.

```python
from pathlib import Path

from sattline_parser.project import parse_graphics_file

model = parse_graphics_file(Path("drawing.y"))
print(len(model.bindings), len(model.errors))
```

## Stability boundary

If a name is not in one of the `__all__` lists above, treat it as internal even
when it is importable. The project layer, the CLI helpers, and the transformer
mixins are deliberately reachable for testing, but their paths and signatures
are not a compatibility promise.
