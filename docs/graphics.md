# Graphics companions

A SattLine program can have a graphics companion file, `.g` in draft mode and
`.y` in official mode. The package parses that file into a `GraphicsModel`: the
bindings, the structural records, the named graphics objects, and the scanner
messages. It does not verify bindings against the code, resolve assets, or
render anything.

## Companion resolution

```mermaid
flowchart TB
    C["code path"] --> S{"suffix"}
    S -->|.x| Y["only .y"]
    S -->|.s, draft| G["only .g"]
    S -->|.g or .y| SELF["itself"]
    Y --> R["path or None"]
    G --> R
    SELF --> R
```

The companion always sits in the code file's own directory, as a `with_suffix`
substitution. It is never resolved through the ordered root list. The body's
suffix decides the artifact family, so a `.x` body pairs only with `.y` and a
draft body pairs only with `.g`. A draft body never picks up an official `.y`,
because that would mix families within one unit. Only a regular file pairs: a
directory named like a companion is not one. See
[project.md](project.md#artifact-formats).

## Parsing

```mermaid
flowchart TB
    F["companion text"] --> H["header line"]
    F --> L["independent binding line scanner"]
    F --> C["GraphicsCursor<br/>sequential reader"]
    L --> IB["inspection_bindings<br/>uncertain candidates only"]
    C --> AB["authoritative bindings<br/>top-level lines and record fields"]
    C --> HG["HistoryGraph records"]
    C --> BG["BarGraph records"]
    C --> AL["AlarmList records"]
    C --> SS["StringSelector records"]
    C --> PD["PictureDisplay records"]
    C --> RR["raw records and raw subrecords"]
    C --> RM["GraphicsMessage values"]
    AB --> M["GraphicsModel.bindings"]
    RM --> M
    IB -.->|"inspection only"| M
    HG --> M
    BG --> M
    AL --> M
    SS --> M
    PD --> M
    RR --> M
```

`parse_graphics_text` reads bindings and records sequentially with
`GraphicsCursor`. Authoritative `GraphicsModel.bindings` come only from that
reader: genuine top-level binding lines and fields inside parsed records before
positioning is lost. A separate regex scanner still offers candidates for
inspection, but its results live only in `GraphicsModel.inspection_bindings` and
never make a variable reference. `parse_graphics_file` stats the file first,
reads it as cp1252, and delegates.

`GraphicsCursor` is the positioning primitive. It tracks source offset, line,
and column while offering line reads, word reads, typed integer, real, and
Boolean reads, exact-length payload reads, and end-of-line checks. Record
readers consume the cursor in order. A record starts with a family line and
ends with a `0` terminator. Declared counts, expected Boolean fields, and
representation flags decide the following fields; fixed line positions and
regex rescans are not parse contracts.

Structural problems become `GraphicsMessage` values, never exceptions. That is
the opposite of the source parser, where invalid syntax raises. A companion is
a serialized configuration blob, and a malformed record should not stop a
project load that is otherwise readable.

A file-level refusal is the exception to that rule. A companion larger than
`MAX_GRAPHICS_COMPANION_BYTES` (4 MiB) raises `GraphicsParseError` before it is
read, because a partially scanned model would misreport what the file says. The
loader maps that error onto `ArtifactLoadError` for a target and
`DependencyParseError` for a dependency, exactly as it maps `OSError` and
`UnicodeError`.

### Strict and inspection positioning

`parse_graphics_text` and `parse_graphics_file` default to
`GraphicsParseMode.STRICT`. An unknown family, unknown subtype, invalid binding
or payload length, missing terminator, or count mismatch makes later
positioning uncertain. The reader records an error, sets `position_lost`, and
stops reading later records; later lines are never reported as reliable
records.

`GraphicsParseMode.INSPECTION` keeps the remainder from the failing record
onward in `GraphicsModel.raw_tail` and `GraphicsModel.raw_records`, still sets
`position_lost`, and still refuses to report later records as reliable.

## Bindings

A binding line carries one of three top-level forms, and serialized record
fields use the same wire shape:

```text
Var  <stored value> <declared length><separator><payload> ...
Expr <stored value> <declared length><separator><payload> ...
Lit  <stored value> <declared length><separator><payload> ...
None <stored value>
```

The authoritative reader consumes bindings from the cursor, both on genuine
top-level binding lines and on fields inside parsed records. `GraphicsBinding`
keeps the fields for top-level and record bindings; `GraphicsFieldBinding`
keeps the same fields for record fields and also keeps the wire `raw_text` and
source span. A declared length greater than the available payload bytes is an
error, not a shortened binding. Display text or any line after positioning is
lost is never promoted to `GraphicsModel.bindings`; the independent
`BINDING_LINE_RE` scanner in `project/graphics_bindings.py` keeps such matches
only as `GraphicsModel.inspection_bindings`, marked as uncertain inspection
results.

Every binding separates these values:

| Field | Meaning |
| --- | --- |
| `kind` | Folded binding kind: `none`, `var`, `lit`, or `expr` |
| `written_kind` | Written spelling of the kind, for record bindings |
| `stored_value` | Written stored value, kept as text |
| `declared_length` | Declared payload length in bytes |
| `separator` | Exact whitespace between the declared length and payload |
| `payload` | Exact declared payload text, including embedded line breaks |
| `payload_bytes` | Exact declared payload bytes |
| `effective_text` | Prefix that fits the 100-byte native text buffer |
| `normalized_payload` | Payload with embedded line breaks converted to one space |
| `expected_datatype` | Property datatype used to parse a literal payload |
| `parsed_value` | Literal, expression, or target value parsed from the payload |
| `conversion` | How `parsed_value` was derived, or `unparsed` |
| `target` | Normalised payload text naming a binding target |
| `position_map` | Normalised payload character map back to file positions |

The reader consumes every declared byte even when the declared payload is longer
than the 100-byte native text buffer. `effective_text` holds only the native
prefix; `payload` and `payload_bytes` preserve the complete declared value.

`parse_graphics_literal_payload` parses a literal from the expected property
datatype, not by guessing from the spelling. Boolean recognises `True`/`On` and
`False`/`Off` with their `t`/`f` forms. Integer accepts an optional sign and digit
underscores. Real accepts a signed decimal or exponent spelling. String-like
datatypes keep the payload text. Time and Duration keep the non-empty trimmed
text. A payload that cannot be parsed from the expected datatype keeps
`parsed_value=None`, `conversion="unparsed"`, and its raw payload.

Binding direction is not inferred, and special Boolean wire forms remain
partial. The raw stored value, kind, separator, and payload stay available so a
consumer can inspect an unrecognised form without losing its source spelling.

### Multiline payloads and positions

A declared payload may cross source lines. The reader consumes the exact
declared bytes including the line terminators. For parsing, embedded CRLF, CR,
or LF becomes one space in `normalized_payload`; `payload` keeps the original
text. `position_map` maps each character of the normalised text back to its
original offset, line, and column, and `span(start, end)` returns the original
source span for a normalised range. Expression spans and literal spans are
rebased through this map, so a token on the second payload line keeps its
original line and column. The same map covers display text and expression
parsing.

### Expression tokenising

`Expr` payloads are parsed with the package's own expression grammar, a small
Lark grammar over the same `SLTransformer`. Keywords are tokenised before
parsing: an identifier token whose folded spelling is a keyword becomes the
canonical keyword token. Quoted identifiers and double-quoted strings are copied
byte for byte, so keyword text inside quotes is never rewritten, and ordinary
identifier spelling is never case-folded. Identifier comparison still uses the
language byte-fold table.

The expression text is parsed on its own, then every span in the resulting node
is rebased into companion coordinates through the payload position map. A
failure to parse an expression becomes a `GraphicsMessage`, not an exception.
The expression-level failure set is deliberately broader than the source
parser's `PARSE_FAILURES`: it catches Lark errors, `RecursionError`,
`ValueError`, `TypeError`, and `IndexError` so companion scanning stays
non-throwing, and it does not mirror the source defect classification.

## Header consistency and syntax version provenance

The first non-empty line may be a quoted syntax header:

```text
" Syntax version 2.23, date: 2026-01-02-03:04:05.000 N "
```

`GraphicsModel.header` retains the raw line, parsed syntax version, and
timestamp, and `GraphicsModel.syntax_version` exposes the parsed version.
`GraphicsModel.header_consistency(source)` compares the graphics header
timestamp and syntax version with the source `HeaderInfo` as companion
consistency facts. It never consults filesystem modification times.

### Legacy stages

Legacy national character translation and legacy colour conversion are not
implemented; both remain unproven. No translation stage runs on modern
companions, and a payload that contains bracket, backslash, or brace characters
keeps its exact text and parsed value. Syntax version and timestamp are
preserved as provenance facts above; the parser does not invent a legacy
translation table or a colour version mapping without a confirmed source table.

## Records

The companion file contains serialized records. A record starts with a family
line and ends with a trailing `0` line.

```mermaid
flowchart TB
    F["family line<br/>1, 2, 4, or 5"] --> B["sequential cursor reads"]
    B --> T["terminator 0"]
    F --> R["typed record model"]
    F --> C["GraphicsCompositeRecord<br/>record_index, family_code, start_line, end_line"]
```

Confirmed families and subtypes:

| Family | Subtype | Model | Contents |
| --- | --- | --- | --- |
| `1` | | `GraphicsHistoryGraphRecord` | Enable, coordinates, graph header, ordered curves and raw non-curve subrecords |
| `2` | | `GraphicsBarGraphRecord` | Enable, coordinates, raw header, ordered subrecords, bars and attached limits |
| `4` | | `GraphicsAlarmListRecord` | Four coordinates, three graphical attributes, stored alarm-list name, end marker |
| `5` | `1` | `GraphicsStringSelectorRecord` | Enable, coordinates, frame colour, alignment, colour binding, integer selector, entries, default |
| `5` | `2` | `GraphicsPictureDisplayRecord` | Enable, coordinates, leading colour/layer integer, bindings, picture table, otherwise path, zoom flag, keep-shape |

Unsupported structures remain raw records or raw subrecords. For example,
HistoryGraph non-curve subrecords stay in `raw_subrecords`, BarGraph header
lines and subrecords stay raw, and both family 5 records retain `raw_lines` for
the entire record.

### HistoryGraph

Each curve retains its variable binding, journal name, journal node, journal
tag, colour bindings, and raw lines together in `GraphicsHistoryCurve`. The
curve tail is read to the next structural boundary or the record terminator, so
older short records that omit trailing groups parse without a fixed layout.
Complete subrecord layouts are partial, so unconfirmed curve lines and
non-curve groups stay raw.

### BarGraph

`GraphicsBarGraphRecord.subrecords` preserves file order. A subtype `3` entry is
a bar; each subtype `4` entry belongs to the nearest preceding subtype `3` bar.
An orphan subtype `4` produces a structural `GraphicsMessage` and is listed in
`orphan_subrecords`. Subrecord layouts remain raw.

### AlarmList

`GraphicsAlarmListRecord` holds the four coordinates, three graphical
attributes, and the stored alarm-list name. An empty or invalid stored name is
preserved as written rather than treated as no object. The `0` end marker is
required.

### StringSelector

`GraphicsStringSelectorRecord` holds enable, coordinates, frame colour,
alignment, display colour binding, integer selector, ordered indexed entries,
and a separate default string. A zero horizontal width is valid and means the
width is calculated.

Alignment maps stored `1`, `2`, `3` to `left`, `centre`, `right`; every other
stored value acts as `centre`. The integer selector binding and the display
colour binding are separate fields.

Duplicate indexes preserve original order in `entries`. `duplicates` exposes
the duplicate index and every stored position, and `duplicate_indexes` lists
them in first-occurrence order. `GRAPHICS_SELECTOR_EDITOR_LIMIT` and
`exceeds_editor_limit` expose the editor limit of 1,000 as a fact separate from
parser resource limits. The parser does not turn duplicates or the limit into
rule severity. `select(index)` returns the first matching entry value and
otherwise returns the separate default.

### PictureDisplay

`GraphicsPictureDisplayRecord` holds enable, coordinates, layer, frame colour,
integer index binding, display colour binding, the picture table, the separate
otherwise path, zoom-in Boolean, and keep-shape. The confirmed wire layout has
one leading integer, stored as `frame_colour` and exposed under `layer` as an
alias; no separate layer wire field is confirmed. Keep-shape retains both its
value and whether the field was present, because its presence depends on the
syntax version.

The declared picture count controls how many indexed entries are consumed
before the otherwise path. `GraphicsPictureTable` has indexed entries in stored
order plus `default_picture`; it never synthesizes an index zero entry. A real
index zero entry and the default picture are separate values.

Picture targets are `GraphicsPictureTarget` values. The representation flag
distinguishes literal targets from dynamic string bindings; a nonzero flag
means bound. Literal targets distinguish:

| Kind | Meaning |
| --- | --- |
| `path` | A path with supported `.emf` or `.wmf` extension, matched case-insensitively, or an unsupported extension preserved as a path |
| `module_reference` | An ordinary or qualified module reference |
| `string_binding` | A dynamic binding target |
| `empty` | An empty otherwise path |

Unsupported image extensions are preserved as paths and are not treated as
module references.

### Graphical module navigation

Picture targets that are module references carry a parsed `navigation` value
and a separate `module_dependency` fact. Module navigation has its own grammar
and resolver in `project/graphics_paths.py`; it is not static dotted reference
syntax and it is not applied to ordinary variable references or executable
module invocations.

```text
0          root module
+          first child
-          enclosing parent module
>          next sibling, wrapping to the first
<          previous sibling, wrapping to the last
*Name      recursive descendant search by name
Name       named sibling search
Unit:      loaded program unit qualifier
```

`parse_graphics_module_path` tokenises every step and preserves its written
text and character offset. `*Name` searches descendants depth first, children in
source order, and selects the first match. A named sibling step checks the
current module first, then earlier siblings backwards, then following siblings
forwards. Sibling steps wrap around their parent's child list. A loaded-unit
qualifier strips a recognised path prefix from the unit spelling and matches
loaded unit names with the CP1252 byte-fold table while preserving the original
spelling.

`GraphicsModuleEnvironment.resolve` walks a module tree and records every
`GraphicsPathStepResult` with every candidate path considered, the selected
path, the resolved unit, and a status of `resolved`, `unit_not_found`,
`start_not_found`, or `step_not_found`. A resolution exposes a
`GraphicsModuleDependency` with kind `module_navigation` and
`is_executable_invocation` false. `GraphicsModel.module_dependencies` collects
the dependency facts from picture display entries and the otherwise path in
record order; a picture display record exposes the same facts from
`module_dependencies`. Valid picture targets keep their raw text, kind, and
existing unsupported-extension path classification.

### Legacy path rows

`GraphicsPictureDisplayRecord.path_rows` and `path_row_lines` remain as a
compatibility view over the indexed entries. `path_row_lines` lists only entry
lines; the otherwise path is not a synthetic indexed row.

```python
@dataclass
class GraphicsPathRow:
    record_index: int
    index_token: str
    index_value: int | None
    kind: Literal["variable", "variable_invalid", "literal"]
    raw_text: str
    span: SourceSpan
```

## Graphical connections

Source graphics files can connect two graphics objects with a wire. Public
format evidence and the source parser establish the authoritative shape: a
`ConnectionNode` anchor placed on a text object or as a standalone node, and a
`PolygonObject` whose polygon type includes `Connection`, where the wire
endpoints lie at the node anchors. The package models each such wire as a
`GraphicsConnectionFact` with span, points, owning companion fields, module and
concrete instance paths, shape outcome, and start and end endpoints.

Endpoints resolve through the loaded project's `ModuleTree`,
`ExpandedModuleInstance` instances, definitions, and parameter bindings, not a
second scope or environment resolver. Resolved, unresolved, ambiguous, and
unproven endpoints use the shared `ResolutionOutcome` model. A resolved
parameter endpoint records whether a textual mapping exists separately from
whether the wire itself supplies the binding: `binding_supply` is
`graphical-only` when no textual mapping is present and
`graphical-and-textual` when both exist. A graphically supplied connection is
therefore distinct from a missing textual mapping. Variables resolve without a
parameter binding supply.

A graphics companion (`.g` / `.y`) has no established wire record layout.
`COMPANION_CONNECTION_RECORD_SHAPE` records that shape as explicitly unproven,
and companion wire records, inspection-only scanner candidates, display text,
raw tails, and records after lost positioning never become authoritative
connection facts. A source `ConnectionNode` whose plain text label is not
preserved by the parsed graphics model resolves as explicitly unproven rather
than guessing from display text. Graphical connections are exposed through the
`graphics-connections` project fact family (`query_graphics_connections` and
`build_graphics_connections`).

## Model

```mermaid
classDiagram
    class GraphicsModel {
        bindings: tuple[GraphicsBinding, ...]
        inspection_bindings: tuple[GraphicsBinding, ...]
        messages: tuple[GraphicsMessage, ...]
        module_dependencies: tuple[GraphicsModuleDependency, ...]
        composite_records: tuple[GraphicsCompositeRecord, ...]
        picture_display_records: tuple[GraphicsPictureDisplayRecord, ...]
        history_graphs: tuple[GraphicsHistoryGraphRecord, ...]
        bar_graphs: tuple[GraphicsBarGraphRecord, ...]
        alarm_lists: tuple[GraphicsAlarmListRecord, ...]
        string_selectors: tuple[GraphicsStringSelectorRecord, ...]
        raw_records: tuple[GraphicsRawRecord, ...]
        header: GraphicsHeader | None
        position_lost: bool
        raw_tail: str | None
        errors
        warnings
    }
    class GraphicsMessage {
        severity: error | warning
        message: str
        line: int
        column: int
        length: int
    }
    class GraphicsBinding {
        kind: str
        raw_text: str
        value: object | None
        span: SourceSpan | None
        stored_value: str | None
        declared_length: int | None
        separator: str | None
        payload: str | None
        payload_bytes: bytes | None
        effective_text: str | None
        expected_datatype: str | None
        parsed_value: object | None
        conversion: str | None
        normalized_payload: str | None
        position_map: GraphicsPayloadPositionMap | None
    }
    class GraphicsFieldBinding {
        kind: none | var | lit | expr
        stored_value: str
        declared_length: int | None
        separator: str | None
        payload: str | None
        payload_bytes: bytes | None
        effective_text: str | None
        expected_datatype: str | None
        parsed_value: object | None
        conversion: str | None
        normalized_payload: str | None
        position_map: GraphicsPayloadPositionMap | None
        raw_text: str
        span: SourceSpan
    }
    class GraphicsModuleDependency {
        path: GraphicsModulePath
        resolved_path: tuple[str, ...] | None
        resolved_unit: str | None
        status: str | None
        kind: module_navigation
    }
    class GraphicsCompositeRecord {
        record_index: int
        family_code: str
        start_line: int
        end_line: int
    }
    class GraphicsPictureDisplayRecord {
        record_index: int
        start_line: int
        end_line: int
        picture_table: GraphicsPictureTable | None
        path_rows: tuple[GraphicsPathRow, ...]
        path_row_lines: tuple[int, ...]
    }

    GraphicsModel --> GraphicsMessage
    GraphicsModel --> GraphicsBinding
    GraphicsModel --> GraphicsCompositeRecord
    GraphicsModel --> GraphicsPictureDisplayRecord
    GraphicsPictureDisplayRecord --> GraphicsFieldBinding
```

`GraphicsModel.errors` and `GraphicsModel.warnings` filter `messages` by
severity while preserving parse order. `bindings` is authoritative;
`inspection_bindings` is inspection-only and never resolves a code variable.

`GraphicsBinding` and the rest of the graphics model are exported by
`sattline_parser.project`. A binding is a project graphics value, not an AST
node, so `sattline_parser.ast.walk` never yields one.

## What the package does not do

- It does not verify that a companion binding's variable exists in the code
  picture. Only parsed source graphical connection facts resolve endpoints
  through the loaded project.
- It does not check that a literal asset path exists on disk.
- It does not correlate companion bindings with a code module.
- It does not validate the UI meaning of an interactor.
- It does not turn selector duplicates or editor limits into findings.
- It does not render or export graphics.

Those are consumer concerns. The graphics model is parsed data with source
positions, nothing more.

## CLI

```bash
sattline graphics drawing.y
sattline graphics drawing.y --json
```

The command refuses a source file (`.s`/`.x`) and `check`/`parse` refuse a
companion, so a companion is never mis-reported as broken source. See
[cli.md](cli.md).

## Tests that pin graphics

| Test | What it protects |
| --- | --- |
| `tests/project/test_graphics_parsing.py` | Binding scan, messages, companion resolution |
| `tests/project/test_graphics_records.py` | Cursor, named records, counts, targets, lost position |
| `tests/project/test_graphics_details.py` | Binding fields, typed literals, multiline position map, module navigation resolver, module dependency facts, syntax provenance |
| `tests/project/test_graphics_connections.py` | Authoritative source connection wires, resolved and unproven endpoints, graphical-only supply, and companion shape refusal |
| `tests/parser/test_parser_core_graphics.py` | AST graph and interactor objects |
| `tests/cli/test_cli_graphics.py` | CLI output and refusal rules |
