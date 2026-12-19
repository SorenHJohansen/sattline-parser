# Parse pipeline

The pipeline turns bytes into a `BasePicture` without ever losing the link to
the original source.

## Stages

```mermaid
flowchart TB
    A["bytes on disk<br/>.s, .x, any extension"] --> B{"is_coded?"}
    B -->|yes, header 0x80 3.1| C["decode_coded_stream<br/>binary framing"]
    B -->|no| D["decode cp1252<br/>strict outside comments"]
    C --> E["source text"]
    D --> E
    E --> F{"is_compressed?"}
    F -->|header flag C or marker heuristic| G["decode #NN markers<br/>skip strings and comments"]
    F -->|no| H["SourceDocument.identity"]
    G --> I["SourceDocument<br/>original, normalized, char_map"]
    H --> I
    I --> J["Lark parse<br/>normalized text"]
    J --> K{"parse error?"}
    K -->|yes| L["remap_parse_error<br/>original coordinates"]
    L --> M["raise<br/>describe_parse_error"]
    K -->|no| N["remap_tree_to_original<br/>AST-visible positions"]
    N --> O["SLTransformer.transform"]
    O --> P{"result is BasePicture?"}
    P -->|no| Q["RuntimeError"]
    P -->|yes| DEPTH{"AST depth over MAX_SOURCE_DEPTH?"}
    DEPTH -->|yes| DEPTHFAIL["SourceTooDeepError<br/>clean parse failure"]
    DEPTH -->|no| R["BasePicture"]
    R --> U["return"]
```

## Encoding: bytes to text

`parse_source_file(path)` reads the file in binary and hands the bytes to
`parse_source_bytes`, which decodes them through `decode_source_bytes`.

- A byte-coded stream starts with `\x80 3.1`. It is decoded by
  `decode_coded_stream` before anything else. The framing is decoded before a
  `SourceDocument` exists, so positions in a coded stream refer to the decoded
  text, not to the bytes on disk. See [glossary](glossary.md) and
  [source-provenance.md](source-provenance.md) for the framing details.
- Everything else is decoded as **Windows-1252** (`cp1252`). This is a strict
  decode with no fallback to UTF-8 or Latin-1. A byte that is undefined in
  cp1252 (`0x81 0x8D 0x8F 0x90 0x9D`) is tolerated **only inside a
  `(* ... *)` comment body**, where it becomes `U+FFFD`. Everywhere else the
  `UnicodeDecodeError` survives.
- A leading UTF-8 byte-order mark (`EF BB BF`) is removed by the byte entry
  points (`parse_source_file`, `parse_source_bytes`, `decode_source_bytes`,
  `source_text_for_parse`, and `load_source_text`) before the cp1252 decode.
  Some editors write one in front of an otherwise cp1252 file, and decoding it
  as cp1252 would produce three characters the grammar rejects. The decoded text
  therefore never starts with `U+FEFF` on those paths. The mark is stripped
  before the coded/compressed classification, so a mark in front of a coded
  stream cannot hide the header. `parse_source_text` and `preprocess_source`
  take a string as given and do not strip a leading `U+FEFF`.
- A line break is CRLF, LF, or a lone CR for every string boundary. The grammar's
  string terminals, the compressed-source scanner, the coded decoder, and
  `SourceDocument.line_col` use that one definition, so line and column numbers
  count all three and a CR-only document reports its physical line. See
  [grammar.md](grammar.md).
- Files are read in binary mode on purpose. `Path.read_text()` performs
  universal newline translation and would silently turn CRLF into LF, changing
  offsets.

`decode_source_bytes` is also the CLI's decoder, so `sattline check` and
`parse_source_file` agree on what a file means.

`load_source_text(path)` is the read-then-decode helper for callers that want
the final plain text and no parse result. It decodes marker-compressed text as
well. It reads the file once, so the coded/compressed classification and the
decoded bytes come from the same snapshot. `source_text_for_parse` deliberately
does **not** decode markers, so provenance stays anchored to the original
markers.

## Preprocessing: text to `SourceDocument`

`preprocess_source(text)` classifies the text and returns a `SourceDocument`.

```mermaid
flowchart LR
    T["source text"] --> H{"first line ends C or N?"}
    H -->|C| COMP["compressed"]
    H -->|N| PLAIN["plain"]
    H -->|no flag| M{"marker heuristic"}
    M -->|strong or dense| COMP
    M -->|weak and no structural keyword| COMP
    M -->|otherwise| PLAIN
    COMP --> D["decode markers with provenance"]
    PLAIN --> ID["identity document"]
```

The header flag is authoritative. The marker heuristic only applies to files
that were not produced by a standard export:

- 50 or more markers outside strings and comments, or
- marker characters at least 2 percent of the non-whitespace text, or
- at least 10 markers and no structural keyword (`MODULEDEFINITION`,
  `TYPEDEFINITIONS`, `MODULEPARAMETERS`, `EQUATIONBLOCK`) outside opaque
  regions.

The decoder is lexically aware. `scan_opaque_regions` finds every string
literal, quoted identifier, and `(* ... *)` comment, including nested comments
and doubled `""` quotes. It applies the lexer's own name boundary rule, so a
quoted identifier is protected exactly where the `NAME` terminal would read one.
Markers are substituted only in the runs of text between those regions, and the
region boundaries stay in the decoder's own data structures: no placeholder is
written into the text, so a source that happens to contain a placeholder-shaped
sequence is ordinary text and cannot change the result or its length growth.
Unknown markers raise `PreprocessError` with the marker's offset in the original
source. A replacement that does not survive from the source is marked
`GENERATED` rather than being given a fake original offset.

## Parsing: normalized text to Lark tree

`parse_source_text` gets the default parser from `_default_parser()`, an
`lru_cache(maxsize=1)` around `create_parser()`, unless the caller supplies
one. `build_lark_parser` compiles the resolved grammar with:

- `parser="lalr"`
- `lexer="contextual"`
- `propagate_positions=True`
- `regex=True`
- the custom `SattLineLexer` registered through `_plugins`
- an optional private Lark cache keyed by package version, parser-kernel source
  fingerprint, grammar fingerprint, Lark and regex versions, interpreter
  major/minor version, start rule, `propagate_positions`, and parser options

Before parsing, `compact_provenance(predicate)` sets a context-local predicate
that tells the lexer whether the input is a coded source. In coded mode a raw
word that spells a keyword is still an identifier; only characters produced by
the decoder become keywords. This is what makes a partially hand-coded file
behave correctly.

## Positions: normalized to original

`remap_tree_to_original(tree, doc)` walks every `Tree.meta` and every `Token`
and rewrites `start_pos`, `end_pos`, `line`, `column`, `end_line`, and
`end_column` into original coordinates. The operation is skipped entirely for
an identity document, so plain sources pay no cost.

On a parse failure, `remap_parse_error(exc, doc)` rewrites the exception's
`pos_in_stream`, `line`, and `column` (and the offending token, when present)
so `describe_parse_error` and every caller see original coordinates. A runtime
tag prevents double remapping.

See [source-provenance.md](source-provenance.md) for the mapping model.

## Transformation: Lark tree to AST

`SLTransformer` is assembled from responsibility mixins and extends Lark's
`Transformer_NonRecursive`. It consumes the tree after remapping, so every
`SourceSpan` it builds already points at the original source. The transformer
reduces the tree with an explicit post-order stack, so a deeply parenthesized
parse tree cannot exhaust the Python call stack. `start()` requires exactly one
`BasePicture` child, attaches the program name found in the header's
`program_date_line`, and raises `ValueError` with the observed child types if
the shape is wrong.

`parse_source_text` verifies that the transformer result is a `BasePicture`.
A transformer that returns anything else is a bug, not invalid input, and
raises `RuntimeError`.

See [transformer.md](transformer.md) for the mixin map.

## Nesting limit

`parse_source_text` accepts at most `MAX_SOURCE_DEPTH` (256) structural levels.
The check uses an iterative traversal, so the check itself cannot overflow.
It follows dataclass fields and containers, so interactor property payloads and
comment values are measured too, not only the nodes that `walk` visits. A
grammar tree left in place by a custom transformer is measured through its
children as well. A deeper result raises `SourceTooDeepError`, a clean parse
failure with the same sentence and hint shape as any other invalid input.

The limit exists because several consumers still recurse over the parsed
structure: validation type inference, `format_expr`, dataclass `repr`/`eq`, and
the pickle-based AST cache. A 256-level cap keeps all of them inside CPython's
default recursion limit with margin. The parse tree is separate: the
non-recursive transformer, the iterative comment flattening, and the iterative
`remap_tree_to_original` mean a source may be deeply parenthesized or carry
deeply nested comments even though its AST stays shallow.

`SourceTooDeepError` subclasses Lark's `UnexpectedInput`, so the CLI findings,
the project loader, the fuzz harness, and the Atheris targets classify it as
invalid input rather than a parser crash. If a custom parser, custom
transformer, or unusually low interpreter recursion limit still raises
`RecursionError`, `parse_source_text` converts it to the same clean error.

## Entry points

| Function | Input | Decodes | Preprocesses | Parses | Validates |
| --- | --- | --- | --- | --- | --- |
| `parse_source_file` | path | yes, including coded and comment-tolerant cp1252 | yes | yes | no |
| `parse_source_bytes` | `bytes` | yes, including coded and comment-tolerant cp1252 | yes | yes | no |
| `parse_source_text` | `str` | no | yes | yes | no |
| `parse_and_validate` | `str` | no | yes | yes | yes, single source |
| `load_source_text` | path | yes, including compressed | no, returns decoded text | no | no |
| `decode_source_bytes` | `bytes` | yes, coded and cp1252 | no | no | no |
| `preprocess_source` | `str` | no | yes | no | no |

## Failure taxonomy

| Failure | Exception | Meaning |
| --- | --- | --- |
| Malformed coded stream | `PreprocessError` | The binary framing is wrong |
| Unknown compressed marker | `PreprocessError` | The text claims a marker the table does not define |
| Undecodable byte outside a comment | `UnicodeDecodeError` | The file is not cp1252 |
| Syntax error | Lark `UnexpectedInput` family | The decoded text does not match the grammar |
| Structure too deep | `SourceTooDeepError` | The parsed structure exceeds the 256-level nesting limit |
| Transformer value error | `ValueError` | The parse succeeded but a value could not be built |
| Transformer defect | `RuntimeError` | Propagates: the transformer returned the wrong type or hit an internal bug |
| Unreadable file | `OSError` | The path could not be read |

`PARSE_FAILURES` in `errors.py` is the shared tuple
`(UnexpectedInput, ValueError, UnicodeError, OSError)`. Every layer that turns
a failed parse into a finding uses it, so a broken file is classified the same
way by `sattline check` and by the project loader.

`RuntimeError` is deliberately **not** in `PARSE_FAILURES`. It is reserved for
a parser defect: `parse_source_text` raises it when the transformer returns
something that is not a `BasePicture`, and a transformer that raises one is
signalling a bug rather than invalid input. Such a failure propagates as a
traceback instead of becoming a finding, so a defect is never reported as a
broken source.

Lark wraps every exception raised inside a transformer rule in `VisitError`.
When the wrapped exception is a `ValueError` or an `UnexpectedInput`,
`parse_source_text` re-raises the original from the wrapper, so a transformer
that rejects the source (a duplicate singular clause, a second module block) is
reported exactly like any other parse failure. Any other wrapped exception stays
inside `VisitError` and propagates as a defect.

## Performance notes

- The default parser is cached for the process.
- Lexer scanner patterns compile lazily per process. Effective terminal-set
  deduplication shares per-state lexer configurations, and each scanner starts
  with per-terminal patterns before promoting to a combined pattern after 256
  matches. `warm_default_parser` prepares only the parser, not every scanner,
  so worker startup and small parses do not compile configurations they never
  reach. No scanner state is persisted; the existing Lark parser cache key
  covers the lexer and parser sources that affect scanner behavior.
- Plain text short-circuits both the source map and the tree walk.
- A `SourceDocument` builds its line index on first use, so a parse that never
  renders a line and column does not scan the original text.
- A `SourceDocument` builds its anchor index on first use too, and every later
  position or range lookup is a bisect. Remapping a marker-dense compressed
  source is linear in the text length; walking a generated run once per token
  would be quadratic.
- Decoding appends into one per-character buffer per stage instead of building
  a list of parts and then concatenating a second copy.
- Parse-tree transformation and position remapping use explicit stacks, so
  their cost follows the tree size rather than the Python call stack.
- The Lark cache is opt-in only through the private cache directory. It is
  never written into the source tree. The per-user directory under the system
  temporary directory and its `lark-cache` child are both checked: POSIX
  requires ownership and mode `0700`, and Windows requires a security
  descriptor whose owner is this user and whose DACL grants write access to
  nobody else. A symlink, a reparse point, or a directory that cannot be proven
  private disables the cache instead of being followed.
- `parse_source_text` reuses a caller-supplied parser and transformer, which is
  how the project loader avoids recompiling the grammar per file.
