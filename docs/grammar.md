# Grammar and tokenization

The canonical grammar is `src/sattline_parser/grammar/sattline.lark`. Everything
else in this document describes how that file is resolved, lexed, and mapped
onto the AST.

## From template to executable grammar

```mermaid
flowchart LR
    LARK["sattline.lark<br/>template with placeholders"] --> SUB["str.format with<br/>GRAMMAR_VALUE_* and GRAMMAR_REGEX_*"]
    CONST["grammar/constants.py"] --> SUB
    SUB --> KW["make_keywords_case_insensitive<br/>keyword terminals to (?i:...)"]
    KW --> RESOLVED["resolved_grammar()"]
    RESOLVED --> FINGER["grammar_fingerprint()<br/>SHA-256"]
    RESOLVED --> BUILD["build_lark_parser()"]
    FINGER --> CACHE["parser cache key"]
    BUILD --> PARSER["Lark LALR parser"]
```

Why a template rather than a literal grammar:

- Keywords and operators are spelled once in `constants.py`, so the grammar,
  the transformer, and the error renderer agree.
- The scanner token table and the grammar can be checked against each other.
- `grammar_fingerprint()` gives the parser cache a stable identity. A grammar
  edit changes the fingerprint, so a warm cache cannot serve the old language.

`make_keywords_case_insensitive` rewrites named terminals:

- `NAME: "Text"` becomes `NAME: /(?i:Text)\b/`.
- `NAME: /pattern/` becomes `NAME: /(?i:pattern)/`.
- Punctuation-only terminals stay string literals.

It uses `(?i:...)` rather than a bare `(?i)` because Lark concatenates terminal
patterns into one alternation, where a leading flag would be illegal.

The `\b` is deliberate. A keyword is a whole word, so it must end at a
non-word character. A source therefore separates a keyword from following text
with whitespace, punctuation, or a line break, and `PRIVATE_MODULEDEFINITION`
is one name rather than the `PRIVATE_` and `MODULEDEFINITION` keywords.

`DateCode_` is the one exception: its rule is `DATECODE_PREFIX SL_DATECODE`, so
a digit after it is the datecode and not part of a longer word. The rewriter
uses `(?![^\W\d])` after that literal: a letter or underscore still blocks the
keyword, a digit does not. `DateCode_1` is therefore the keyword and `1` in the
datecode slot, while `DateCode_x` stays one name there. In an identifier
position the contextual lexer does not accept `DATECODE_PREFIX`, so
`DateCode_1` is one identifier again.

## Grammar shape

```mermaid
flowchart TB
    START["start"] --> HEADER["header_lines"]
    START --> BASE["base_picture_module"]

    HEADER --> H1["syntax_version_line"]
    HEADER --> H2["original_file_date_line"]
    HEADER --> H3["program_date_line"]
    HEADER --> H4["change_description?<br/>comment"]

    BASE --> MH["module_header"]
    BASE --> BODY["module_body"]

    MH --> HL["module_header_layout?"]

    BODY --> SEC["module_section*"]

    SEC --> RDEF["datatype_typedefinitions<br/>TYPEDEFINITIONS record+"]
    SEC --> MDEF["moduletype_definitions<br/>TYPEDEFINITIONS moduletype_definition+"]
    SEC --> MP["moduleparameters"]
    SEC --> LV["localvariables"]
    SEC --> SUB["submodules"]
    SEC --> MD["moduledef"]
    SEC --> MC["modulecode"]

    MC --> SEQ["sequence"]
    MC --> EQ["equationblock"]

    MD --> CLIP["clippingbounds"]
    MD --> OPTS["moduledef_opts"]
    MD --> GO["graph_objects?"]
    MD --> IO["interact_objects?"]
```

The top level is deliberately small: three quoted header lines, then one
`BasePicture` module. A syntactically incomplete top-level unit fails here
before any nested construct is considered.

### Header lines

`syntax_version_line`, `original_file_date_line`, and `program_date_line` are
all `STRING` tokens. The transformer keeps all three inside `HeaderInfo` on the
root `BasePicture`, together with the optional `change_description` comment, and
derives `program_name` from the `name:` field of the program date line.
`HeaderInfo` also exposes the written syntax version, original file date, and
program date. A line the package does not recognise keeps its text and yields
`None` for the field it lacks, so a shadow header from an invalid-input fixture
is preserved rather than rejected.

### Module structure

| Rule | What it represents |
| --- | --- |
| `module_header` | `Name Invocation [ (x,y,x,y,x) arguments ]`; the layout parentheses are optional |
| `module_header_layout` | `(x,y,x,y,x) arguments`, including coordinate tails and nested clipping annotations |
| `base_picture_module` | The root module; the trailing `ENDDEF` and its `;` may be omitted together, but a written `ENDDEF` requires its `;` |
| `invocation_new_module` | A nested module body with its own `MODULEDEFINITION ... ENDDEF ;` |
| `invocation_module_type` | A reference to a named module type, with optional parameter transfers and a required `;` |
| `module_options` | A parenthesised option group containing one or more `Frame_Module` or `GroupConn = [GLOBAL] name` options, comma or whitespace separated |
| `frame_module` | `Frame_Module`, a pure container option |
| `scan_group` | `GroupConn = [GLOBAL] name` |
| `moduletype_definition` | `Name = [PRIVATE_] MODULEDEFINITION ... moduletype_options? ... ENDDEF ;` |

`module_body` is `module_section*`. A section is one of
`typedefinitions_section`, `moduleparameters`, `localvariables`,
`submodules`, `moduledef`, or `modulecode`. `typedefinitions_section` chooses
one homogeneous alternative, `datatype_typedefinitions` or
`moduletype_definitions`, so one occurrence cannot mix records and module types.
A body may be empty, omit
`ModuleDef`, repeat or reorder sections, and contain `ModuleCode` without a
`ModuleDef`. A `ModuleCode` may also be empty, and repeated `ModuleDef` or
`ModuleCode` sections are accepted. The transformer keeps each section's kind
and order on `sections` because repetition and order can matter to later
stages.

`datatype_typedefinitions` is `TYPEDEFINITIONS record+` and
`moduletype_definitions` is `TYPEDEFINITIONS moduletype_definition+`. Each
occurrence selects one alternative and contains declarations of that kind only;
record declarations and module-type declarations require separate repeated
`TYPEDEFINITIONS` occurrences. A record is not a standalone module section. A
record's closing `;` is required, and a missing record semicolon is a parse
error.

A nested invocation and a module-type invocation end with an invocation tail
whose `;` is required. A missing final invocation semicolon is a parse error.
The root body's closing `ENDDEF` and its `;` may still be omitted together; a
written `ENDDEF` requires the `;`.

### Data types

```
typedefinitions_section:  datatype_typedefinitions | moduletype_definitions
datatype_typedefinitions: TYPEDEFINITIONS record+
moduletype_definitions:   TYPEDEFINITIONS moduletype_definition+
record:                   NAME STRING? "=" RECORD_KW sl_datecode? variable_list? ENDDEF_KW module_end_comment? ";"
variable_group:           variable_item ("," variable_item)* ":" GLOBAL_KW? NAME
                          (CONST_KW | STATE_KW | OPSAVE_KW | SECURE_KW)* opt_var_init? ";"
variable_item:            NAME (STRING | STRING_CRLF)?
moduletype_definition:    NAME module_typedescription? "=" PRIVATE_KW? MODULEDEFINITION sl_datecode? moduletype_options? module_body ENDDEF_KW module_end_comment? ";"
```

A record is a name, an optional description, `= RECORD`, an optional datecode,
a field list, and `ENDDEF ;`. Records and module-type declarations appear in
separate homogeneous `TYPEDEFINITIONS` occurrences. A variable group shares a datatype and a set of
attributes among one or more names. The `variable_item` description accepts
`STRING_CRLF` because real sources occasionally contain an unterminated string
in that position.

### Expressions

```mermaid
flowchart TB
    E["expression"] --> TERN["ternary_if<br/>IF ... THEN ... ELSIF ... ELSE ... ENDIF"]
    E --> OR["or_expression"]
    OR --> AND["and_expression"]
    AND --> NOT["not_expression"]
    NOT --> CMP["comparison_expression"]
    CMP --> ADD["additive_expression"]
    ADD --> MUL["multiplicative_expression"]
    MUL --> UN["unary_expression"]
    UN --> TERM["term"]
    TERM --> FC["function_call"]
    TERM --> PAREN["( expression )"]
    TERM --> VAR["variable_name"]
    TERM --> VAL["value"]
```

Precedence, lowest to highest: ternary, `OR`, `AND`, `NOT`, comparison,
additive, multiplicative, unary, term. The transformer folds binary operators
left-associatively into `BinOp` and flattens `OR`/`AND` chains into `BoolOp`
with an operand tuple.

Unary operators and `NOT` are single-operator rules at their precedence level:
`unary_expression` is `(PLUS | MINUS) term` and `not_expression` is
`NOT comparison_expression`. A repeated operator at the same level therefore
requires parentheses around the inner operand: `-(-X)` and `NOT (NOT Flag)` are
accepted, while `--X`, `-+X`, and `NOT NOT Flag` are rejected. The AST records
the nested `UnaryOp` or `NotOp` when the inner operand is parenthesized.

`variable_name` is `NAME (DOT NAME)* STATE_SUFFIX?`, so `Pump.State`,
`Record.Field`, and `Counter:Old` are all one reference shape. A quoted `NAME`
such as `'A.B'` is one segment even when it contains a period; see
[Identifiers and name folding](#identifiers-and-name-folding).

### Sequences and SFC

```
sequence:       (SEQUENCE _sequence_tail ENDSEQUENCE
                | OPENSEQUENCE _sequence_tail ENDOPENSEQUENCE)
_sequence_tail: NAME? quoted_description? seq_control_opt? layout? layer_info? sequence_body
quoted_description: STRING
layout:         codeblock_coord objsizedef
seq_control_opt: "(" seq_control_option ("," seq_control_option)* ")"
seq_control_option: SEQCONTROL | SEQTIMER
sequence_body:  (code_comment | seq_element)+
seq_element:    seqinitstep | seqstep | seqtransition | seqtransitionsub
                | seqsubstep | seqsub | seqalternative | seqparallel
```

The opener and the closer must match: `SEQUENCE` ends with `ENDSEQUENCE` and
`OPENSEQUENCE` ends with `ENDOPENSEQUENCE`. The shared tail is an inlined rule
(a leading underscore), so the transformer sees the same item order as a single
rule would give it. `Sequence.type` keeps the opener spelling.

The sequence header is mostly optional: name, quoted description, options,
layout, and layer. `quoted_description` is a quoted `STRING` that may follow
the name; the transformer keeps its inner text in `Sequence.description`, with
an empty description `""` distinct from an absent one (`None`).

`seq_control_opt` requires a nonempty comma-separated list of `SEQCONTROL` and
`SEQTIMER` options in any order. Repeated options are accepted and enable the
same flag. Empty parentheses, a bare comma, and whitespace without a comma are
rejected. `Sequence.seq_options` preserves the written option order and
repetitions, while `seqcontrol` and `seqtimer` are derived flags.

`layout` is the required `COORD`/`OBJSIZE` pair when present: either half alone
is rejected. An omitted layout leaves `Sequence.position` and `Sequence.size`
as `None`.

Every position-bearing element goes through `seq_element`, so one transformer
hook can attach the element's source span. `SEQFORK` is a suffix of its host
step or transition, not an element of its own.

The accepted body shapes are documented in
`validation/sequences.py` and enforced after parsing, so a comment is accepted
anywhere inside a sequence body. That is deliberately wider than the native
readers, which decide per position: this grammar accepts a comment wherever the
token can shift, so a comment the language rejects is parsed rather than
refused. See [validation.md](validation.md).

### Equation blocks

The `equationblock` rule accepts the `EQUATIONBLOCK` and `EQUATIONS` keywords:

```
equationblock: (EQUATIONBLOCK | EQUATIONS) NAME? quoted_description? layout?
               layer_info? ":" (code_comment | statement)*
```

Both keywords are accepted and kept distinct in the AST (`Equation.kind`). The
name, quoted description, coordinates and size, and layer are optional; only
the statement list is required and it may be empty. A quoted description after
the optional name is preserved in `Equation.description`, with `""` distinct
from `None`. `layout` uses the same required `COORD`/`OBJSIZE` pair as a
sequence: either half alone is rejected, and an omitted layout leaves
`Equation.position` and `Equation.size` as `None`.

### Module definition and graphics objects

`moduledef` carries `ClippingBounds`, layout options, and optional
`GraphObjects` / `InteractObjects` sections. Coordinates can carry tails:
`:InVar_`, `:OutVar_`, or a full expression. The distinction between
`REAL` and `REAL_NOTAIL` (and the matching `SIGNED_INT`, `BOOL`, and `STRING`
variants) exists because a value followed by `:` at the end of a line is a
tail, not a plain value. The `NOTAIL` terminals use a negative lookahead and
have priority 1. `BOOL` accepts `True`, `False`, `On`, and `Off`; `On` and
`Off` have the same meaning as `True` and `False`.

### Numeric literals and signs

A numeric literal may use underscores between decimal digits in the integer
part, fractional part, and exponent: `1_000`, `1_2.3_4e5_6`, and `2_5e1_0` are
accepted. An underscore is allowed only between digits in a numeric token, so
`1_`, `1__0`, `1_.0`, `1._0`, `1.0_`, `1_e2`, `1e_2`, `1e2_`, and `1e2__3` are
rejected as numeric literals; `_1` is a valid identifier name, not a number. The
literal's written spelling is preserved in `IntLiteral.written` and
`FloatLiteral.written`, and the formatter writes that spelling back.

A numeric literal may carry a leading `+` or `-` only where a literal may
start. The terminals use a negative lookbehind: after an identifier character,
a digit, `)`, `"`, or `]` the sign is the binary operator, not part of the
next literal. So `1+2`, `1-2`, and `A-1` parse as expressions, while `= -5`,
`( -1.0`, and `* -2` keep a signed literal. A sign inside an exponent
(`1e-3`, `1.0E+10`) belongs to the same literal. Signed coordinates and layout
values are the reason the sign is still accepted at the start of a literal: a
value list separates two literals with nothing but whitespace, so `-1.0 -1.0`
is two values and the second sign cannot be a binary operator. That keeps the
sign in the literal, and `unary_expression` covers the positions where no
literal may start. A consequence is that `1 +2` in an expression reads as two
values, so a source spells a binary operator with no space after it (`1+2`) or
with a space on both sides (`1 + 2`).

## Tokenization

### Line terminators

A line break is CRLF, LF, or a lone CR. The definition is the same in the
grammar's string terminals, the compressed-source scanner, the coded decoder,
and `render_ide_text`, so a CR is never ordinary text for one of them and a line
break for another.

Line and column numbers use the same three terminators. `SourceDocument.line_col`,
the AST span remap, and the diagnostic excerpt all split at CRLF, LF, or a lone
CR, so a plain document written with lone CR terminators reports the physical
line and column of a position. The coded decoder and `render_ide_text` emit
CRLF, so a document that goes through either of them reports the same positions
as before.

- `STRING` and `STRING_NOTAIL` contain no line break, so a lone CR ends the
  literal exactly as LF does, and an unclosed literal is a syntax error.
- `STRING_CRLF` is the unterminated description: it ends at the first line break
  and consumes that terminator, whichever of the three it is.

### Lexer selection

The parser is built with `lexer="contextual"`, but the `ContextualLexer` plugin
is replaced by `SattLineLexer`.

```mermaid
stateDiagram-v2
    [*] --> Code
    Code --> Code: ordinary token
    Code --> Comment: COMMENT_START
    Comment --> Comment: COMMENT_TEXT
    Comment --> Comment: COMMENT_START (depth + 1)
    Comment --> Code: COMMENT_END at depth 1
    Comment --> Comment: COMMENT_END at depth > 1
    Code --> [*]: EOF
```

`SattLineLexer` keeps a comment-depth counter **per lexer run**, not on
`self`. The parser and its lexer are cached and shared, so instance state would
leak between concurrent parses. At depth 0 it delegates to the ordinary
per-state lexer. At depth greater than 0 it delegates to a dedicated comment
lexer that only recognizes `COMMENT_START`, `COMMENT_END`, and `COMMENT_TEXT`
and is oblivious to parser state.

`COMMENT_TEXT` is removed from every per-state accepted-terminal set, so comment
text is only ever produced by the dedicated comment lexer. Both delimiters are
kept for the error path: `COMMENT_START` is accepted in every state, so a
comment opener in a position the grammar does not allow reaches the parser as
`(*` and the diagnostic names it, and the fallback lexer keeps `COMMENT_END`, so
a rejected `*)` is reported as the comment end rather than as the `*` that
`MULTIPLY` matches on its own.

Per-state lexers are deduplicated by their effective accepted-terminal set
after ignore and always-accept filtering, so states that differ only in
nonterminals or ignored names share one `BasicLexer`. Lexer validation and
terminal-collision checks run once for the root and comment configurations.
The root and comment scanners compile lazily on first use: each starts with
one pattern per accepted terminal, which lets the active regex module reuse
compiled terminal patterns across configurations, and promotes to the standard
combined alternation after 256 match calls for long-lived processes. Scanner
state is not persisted in the parser cache; the existing Lark cache key still
covers the grammar fingerprint, lexer and other parser-kernel source files,
Lark and regex versions, interpreter, package, start rule, positioning, and
parser options.

### Comment roles

Comments are not stripped. The grammar gives them roles:

| Rule | Role |
| --- | --- |
| `code_comment` | A comment inside a `ModuleCode`, equation block, or SFC body |
| `comment_stmt` | A comment followed by `;` in statement position |
| `module_typedescription` | A description comment in a module header or definition |
| `module_end_comment` | The comment after `ENDDEF` |
| `comments` | A generic comment run in a structural position |

The transformer turns the role-tagged nodes into `CodeComment` values on the
matching AST field. A comment that is syntactically legal but has no AST home is
not attached and is not retained by the returned AST; it is never silently
attached somewhere else. In particular, a `comments` run in a `ComButProc_` body
or inside a colour assignment has no AST field; only `interact_body` comments
become `CodeComment` values.

Comment positions are structural. A comment is accepted in code, in an SFC
body, in the header's change-description slot, after a module header or
definition, after `ENDDEF`, and in a `SUBMODULES` run, including a comment
between the last submodule and the following `ModuleDef`. It is not accepted
between two variable declarations, between `MODULECODE` and its first equation
block or sequence, or at a bare position with no comment production. Those
positions have no production for a comment, so the parser reports the comment
rather than silently dropping it.

### Identifiers and name folding

The `NAME` terminal:

- does not match any keyword (`IF`, `THEN`, `ELSE`, `ELSIF`, `ENDIF`, `AND`,
  `OR`, `NOT`, `True`, `False`, `On`, `Off`, `SUBSEQSTEP`);
- may not begin with a decimal digit. A leading digit would be read as a numeric
  literal wherever a literal may start, so `1E5` is the number `100000.0` in an
  expression and a declaration named `1E5` is rejected with `expected a name`
  rather than becoming a name no expression can reference. The quoted form
  spells such a name: `'1E5'`;
- accepts letters, marks, `_`, `'`, digits after the first character, and every
  printable CP1252 byte;
- accepts a quoted identifier `'...'`, whose body holds no apostrophe and never
  spans a line break. A period inside the quotes is content and remains part of
  the same identifier segment. The lexer and the compressed-source scanner
  share this boundary (see [source-provenance.md](source-provenance.md));
- accepts an identifier of any length.

The language limits a declared identifier to 20 bytes, and a quoted
identifier's capacity includes both quote delimiters, so a longer spelling is a
validation finding (`SL-V038`) with the declaration's span rather than a lexer
error. Keeping the lexer permissive means the source parses and the finding says
what is wrong, instead of pointing at the twenty-first character as an
unexpected one.

A sidecar dependency line is not limited by the 20-byte declaration capacity.
Raw entry extraction removes known path prefixes (`:`, `/`, `\`, and `%LIBS%`)
before lookup and preserves both the original and extracted values. A line
beyond the 100-byte native destination is truncated on reading while the
original text and the delivered name are preserved. The extracted name is
validated against the identifier character set so it cannot carry a path, and
an unsafe name is reported while the logical name is preserved. Raw sidecar
entries keep those facts and positions. A body whose declaration exceeds the
20-byte capacity is reported by `SL-V038` like any other declaration.

A dotted reference is split into `IdentifierSegment(spelling, quoted)` values by
`parse_identifier_segments`. Splitting happens only on periods outside single
quotes, so `'A.B'.C` has two segments and `'A.B'` remains one; each segment
keeps its original spelling and whether quotes were present. `VarRef.segments`
holds the parsed tuple, and analyzer splitting uses those segments rather than a
naive split on `.`.

Identifier comparison is not Unicode case folding. The cached
`fold_identifier` key, published by the top-level package, implements the
CP1252 byte table used by the language:

```mermaid
flowchart LR
    N["identifier"] --> A{"ASCII?"}
    A -->|yes| U["uppercase"]
    A -->|no| B["encode cp1252 byte"]
    B --> T["look up fold byte"]
    T --> C["decode cp1252"]
    C --> R["folded identity"]
```

The table folds `a-z` to `A-Z`, `0x9A` to `0x8A`, `0x9C` to `0x8C`, `0xE0-0xF6`
to `0xC0-0xD6`, `0xF8-0xFE` to `0xD8-0xDE`, and `0xFF` to `0x9F`. Everything
else is identity, so `ß` does not fold and `Straße` never equals `STRASSE`.
Quoted identifiers compare including their quotes, with folding applied inside.

The project layer compares filesystem paths with the platform's own rule
(`os.path.normcase` through `ArtifactIdentity`), which is a different question
from language identity.

### Keywords are case-insensitive

`moduledefinition` and `EndDef` parse exactly like `MODULEDEFINITION` and
`ENDDEF`. The rewriting happens in `keywords.py` after the constants are
substituted. String literals, comment text, and quoted identifiers are
unaffected because only terminals defined in the template are rewritten. A
keyword is a whole word, so a source separates it from the following token:
`PRIVATE_MODULEDEFINITION` is one name, not adjacent keywords. The datecode
prefix is the exception, because the rule after it is a number: `DateCode_1`
is the keyword and `1`.

### Raw words in coded files

A coded source stores keywords as fixed-width `#NN` codes but may contain raw
words that spell a keyword. In coded mode, the lexer retypes a raw keyword-like
word to `NAME` unless the decoder produced its characters. The raw literal
spellings `True`, `False`, `On`, `Off`, and `Default` are exempt because the
compressor always writes them unencoded.

A raw `DateCode_` is the other exception: the rule that follows it is a number,
so a raw prefix with a digit after it stays the keyword half of the
`DATECODE_PREFIX SL_DATECODE` pair instead of becoming an identifier. The
decision reads the text after the token rather than lexing ahead, so the parser
stays in charge of the lexer state.

Two grammar keywords have no scanner code: `EQUATIONS` and `IntObjPickButton`.
A compact document cannot spell them, and the failure is clean; see
[source-provenance.md](source-provenance.md). `NewWindow` is not a keyword
terminal: it is a procedure name that an interactor calls, so a compressed
document writes it literally.

This is a lexical decision, not a grammar one.

## Tests that pin the grammar

| Test | What it protects |
| --- | --- |
| `tests/parser/test_parser_core_grammar.py` | Grammar resolution, keyword casing, terminal spellings |
| `tests/parser/test_parser_core_comments.py` | Nested comments, role tagging, comment preservation |
| `tests/parser/test_parser_core_syntax_forms.py` | Accepted and rejected syntax forms |
| `tests/parser/test_wave2_grammar_compat.py` | Numeric underscores, sequence options, optional layout and descriptions, module sections, repeated unary and NOT, mapping targets, quoted value rules, and identifier segments |
| `tests/parser/test_parser_core_corpus.py` | Every corpus fixture behaves as declared, including repeated module sections and `ModuleCode` without `ModuleDef` |
| `tests/parser/test_parser_core_provenance.py` | Positions after decoding |
| `tests/parser/test_parser_core_fuzz.py` | No crash or timeout on hostile input |
