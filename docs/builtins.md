# Builtins

The `builtins/` package holds the parser's builtin **language facts**: function
signatures, string value facts, and record field specifications. It contains no
validation policy and no consumer-specific data. Consumers decide what to do
with a signature, a string operation outcome, or a field list.

## Function catalogue

```mermaid
flowchart LR
    SRC["scripts/builtin_catalogue_source.json<br/>authored source"] --> GEN["scripts/gen_builtin_catalogue.py"]
    GEN --> CAT["src/sattline_parser/builtins/catalogue.json<br/>generated, shipped"]
    CAT --> FUN["builtins/functions.py<br/>typed registry and lookup"]
    FUN --> VAL["validation/builtins.py<br/>arity and write-position view"]
    FUN --> CONS["consumer code"]
```

`catalogue.json` is generated. Never edit it by hand.

```bash
python scripts/gen_builtin_catalogue.py          # rewrite catalogue.json
python scripts/gen_builtin_catalogue.py --check  # verify it is current
```

A test runs the `--check` path, so a stale catalogue fails the suite.

### What the catalogue carries

| Bucket | Count at the time of writing | Meaning |
| --- | --- | --- |
| Documented total | 171 | Manual-documented names (`documented_total`); 169 typed plus 2 untyped |
| Documented, typed | 169 | Full signature transcribed from the public manuals |
| Documented, untyped | 2 | `GetPrivilegeFlag`, `ResetPrivilegeFlag`; no transcribed parameter list, and their recorded arity is zero arguments |
| Typed entries | 369 | Typed entries across every carried bucket (`typed_entries`) |
| Carried total | 371 | Every entry in `BUILTIN_FUNCTIONS` (`carried_total`); 171 + 191 + 9 |
| Internal registrations | 191 | Names the system binds for compiled programs; no public manual describes them |
| Not located | 9 | Names kept only so arity checks keep working; listed under `meta.not_located` |

The generated header records these numbers. `documented_total` excludes
`not_located` and `internal` so it stays comparable with the manual's own
count. `typed_entries` counts the typed rows across all 371 carried names, so it
equals `carried_total - untyped_entries`.

### Catalogue availability and completeness

`meta.availability` records that the universal catalogue is not complete:
`universal_complete` is `false`, and the configuration-bound bucket has a
count of 133 registrations that stay out of the universal table. These names
depend on the workstation configuration and are not carried as universal
entries. `CATALOGUE_AVAILABILITY` exposes the same facts as a value object.

`classify_builtin_call(name, configured_names=..., active_catalogue_complete=...)`
returns a `BuiltinNameResolution` whose status is `known`,
`configuration_bound`, `unresolved`, or `unknown`. A name is definitively
unknown only when the active catalogue is stated to be complete and the
configuration adds no names and does not supply that name. Every other
unrecognised name stays unresolved, so validation does not emit a definitive
missing-name error for it. The shipped default is unresolved because the
universal catalogue is not complete.

The known zero-argument privilege registrations `GetPrivilegeFlag` and
`ResetPrivilegeFlag` record an arity of zero. Optional trailing parameters stay
optional; workstation defaulting for omitted trailing arguments is not assumed
and does not make them mandatory.

The internal and not-located buckets are kept because shipped library sources
call those names. A call to one now gets arity and argument checks instead of
passing silently. This is a deliberate trade: the package knows the arity even
when it does not know the full documentation.

### Parameter model

```python
@dataclass(frozen=True, slots=True)
class BuiltinParameter:
    name: str
    datatype: str
    direction: BuiltinDirection   # "in", "in var", "out", "inout"
    sorting: BuiltinSorting       # "RS", "WS", "RS/WS", "NoS"
    ownership: BuiltinOwnership   # "RO", "WO", "RO/WO", "NoO"
    permitted_types: tuple[str, ...] = ()
    collection_role: BuiltinCollectionRole = "none"
    effects: tuple[BuiltinArgumentEffect, ...] = ()
    optional: bool = False
    accepts_const_string: bool = False
```

`permitted_types` narrows a wide documented datatype to the argument types the
operation actually accepts. `ABS` documents `AnyType` for its argument and
permits only `Integer` and `Real`; Boolean and record arguments are rejected by
the argument-type check. An empty tuple means the documented `datatype` is the
accepted set.

`collection_role` records an argument's structural role in a collection
operation: `collection`, `element`, `index`, `count`, `key`, `result`, or
`none`. It is separate from the parameter direction.

`effects` records side effects on the argument separately from its direction.
An explicit list in the catalogue describes cursor and status effects that a
direction alone does not express, such as `GetStringPos` reading a cursor from
an `inout` string without writing it. When an entry omits the list, the parser
supplies the direction default: `in` and `in var` read the value, `out` writes
it, and `inout` reads and writes it.

Optional parameters are trailing-only. The generator rejects a required
parameter after an optional one. The validator uses the leading required count
as a call's minimum arity.

`accepts_const_string` marks a written string parameter that is a cursor rather
than a data write. `GetStringPos` and `SetStringPos` use it for their first
parameter, so a Const string is accepted there even though the documented
direction is `inout`. The exemption covers the Const-write finding only: the
argument is still checked for being a variable reference and for matching the
declared `String` datatype. The flag lives in the catalogue data, not in
validator code.

`BuiltinFunction` also carries `kind` (`function` or `procedure`), `return_type`,
`return_rules`, `precision_scangroup`, and `typed`. A `typed=True` entry derives
its arity from its parameter list. A `typed=False` entry must record `arity`
explicitly: a non-negative integer, or `null` when the documented arity is not
known. `null` means no arity, direction, or datatype check runs for a call to
that name, because an untranscribed list must not be read as "takes no
arguments". A string-literal argument stays rejected there, because no
documented parameter accepts one. The generator rejects an untyped entry that
omits `arity`, and rejects an `arity` on a typed entry so the two copies cannot
drift.

`kind`, `return_type`, and `return_rules` are separate facts. A procedure
carries no return type, so validation reads `kind` to reject a known procedure
used where a value is required (`SL-V060`) and a known function result used as
a statement (`SL-V061`). A `null` return type on a function is unproven unless
an argument-dependent rule resolves it. `BuiltinReturnRule` records one rule:
an argument position, the argument datatype it matches, and the return type for
that match. `ABS` has `Integer` to `Integer` and `Real` to `Real` rules, and its
`resolve_return_type` returns unproven for any other or unknown argument type.
The validator rejects a Boolean or record `ABS` argument through
`permitted_types`, and expression typing selects the result type through the
return rules.

### Name lookup

Function names are case-insensitive and use the same `fold_identifier` as the
rest of the language. `BUILTIN_FUNCTIONS` is keyed by canonical name;
`get_function_signature` resolves aliases. `EqualString` is documented with
that spelling; the catalogue carries `equalstrings` as the canonical key and
`EqualString` as an alias.

`BUILTIN_FUNCTIONS`, `BUILTIN_ALIASES`, and `CATALOGUE_META` are read-only
`FrozenMapping` views built at import, not dicts. A caller cannot mutate the
table validation is reading, and an item assignment or deletion raises
`TypeError`. `FrozenMapping` is exported from `sattline_parser.ast`, and it is a
`collections.abc.Mapping`, so a consumer can read the table through the abstract
class and does not have to depend on the concrete type.

## String value facts

`builtins/strings.py` holds policy-free facts about native string values and
the confirmed core string operations. A `StringValue` has its own stored text,
one-based byte cursor, and byte capacity. Lengths and positions count CP1252
stored bytes, where each stored character maps to one CP1252 byte. The default
capacities are:

| Datatype | Capacity in bytes |
| --- | --- |
| `String` | 40 |
| `IdentString` | 10 |
| `TagString` | 30 |
| `LineString` | 80 |
| `MaxString` | 140 |

`STRING_STATUS_SUCCESS` is `1`, the common invalid or range status is `-70`
(`STRING_STATUS_INVALID` and `STRING_STATUS_RANGE`), and truncation is `-13`
(`STRING_STATUS_TRUNCATED`). Operation-specific status codes that are not
confirmed are never invented.

Each operation returns a `StringOperationOutcome` with the result value, a
separate `StringStatusEffect` for the status argument when the operation has
one, and separate `StringArgumentEffect` values for changed string arguments.
This keeps status and argument effects independent of parsed expressions.
`CORE_STRING_OPERATIONS` and `get_string_operation` expose the confirmed table:

| Family | Builtins | Confirmed facts |
| --- | --- | --- |
| Position get/set | `GetStringPos`, `SetStringPos` | One-based cursor; set accepts 1 to `min(capacity + 1, 65000)`; no padding; failure preserves the cursor |
| Length/capacity get | `StringLength`, `MaxStringLength` | Preserve the cursor and take no status argument |
| Clear | `ClearString` | Empty text, cursor 1, capacity unchanged |
| ASCII read | `GetASCII` | Byte at cursor advances except at capacity; out of range returns space and error |
| ASCII insert | `InsertASCII` | Byte 0 to 255; shifts or pads; error advances cursor while text stays unchanged; the five CP1252-undefined bytes (`0x81`, `0x8D`, `0x8F`, `0x90`, `0x9D`) return an explicit unsupported-byte outcome that preserves the argument unchanged |
| Blank insert | `PutBlanks` | Negative or overflow fails before edit; success advances; zero count can pad to cursor |
| String insert | `InsertString` | Reads source from position 1, preserves source cursor; success advances destination; truncation can leave cursor at the original position |
| Cut | `CutString` | Removes from cursor, shifts tail, keeps cut position; zero count at end succeeds |
| Extract | `ExtractString` | Reads from source cursor, preserves source cursor, replaces destination and resets its cursor; failure leaves destination |
| Copy | `CopyString`, `CopyStringNoSort` | Reads source from 1 and resets destination cursor; fit succeeds, overflow retains prefix with truncation status |
| Concatenate | `Concatenate` | Reads both sources from cursors, writes at destination cursor, space-fills prefix, ends cursor after text, reports truncation |
| Numeric to string | `IntegerToString`, `RealToString` | Width is a minimum, zero allows unpadded text, cursor advances by formatted width, bounds are checked |
| String to numeric | `StringToInteger`, `StringToReal` | Reads at cursor and commits on success; failure preserves cursor and checked overflow is an error |
| Match | `StringMatch` | Pattern supports `*`; search reads from cursor and can update it on match; known size rejection |
| Equal | `EqualString` | Full byte length and optional case-insensitive comparison; preserves cursors |
| National case conversion | `NationalLowerCase`, `NationalUpperCase` | Destination cursor clamps source position to result length; nation code and truncation are checked |

An unsupported byte from `InsertASCII` sets `StringOperationOutcome.unsupported_ascii_code`
to the requested value and `is_unsupported_ascii_byte` to `True`; the outcome
does not report success and its `"Str"` effect keeps the original value. The
precise native SattLine result for those five undefined CP1252 bytes remains
unconfirmed, so no storage or status behavior is invented for them.

Unknown conversions, mutable `ConstString` behavior, formatting edge cases, and
partial conversions stay outside the table because their behavior is not
confirmed.

## Record field specifications

`builtins/records.py` holds:

- `BUILTIN_RECORD_SPECS`: an ordered, read-only `name -> tuple[(field, datatype), ...]`
  mapping for every builtin record datatype;
- `OPAQUE_BUILTIN_RECORD_NAMES`: native handles whose fields are not
  addressable;
- `FIELDLESS_BUILTIN_RECORD_NAMES`: names with no fields at all;
- `BUILTIN_DECLARED_DATATYPE_NAMES`: every builtin scalar and record datatype
  name declared in `builtins/records.py`.

The tables cover the builtin datatype reference in the public manuals and the
datatype declarations a system configuration ships. `BUILTIN_DECLARED_DATATYPE_NAMES`
holds the scalar and record names; validation also accepts the system datatype
aliases `AnyType`, `TextFile`, and `Window` as builtin unresolved datatypes, so
they resolve but are not record specs.

An empty spec means "declared, shape not modelled". Six names carry one:
`tObject`, `ArrayObject`, and `QueueObject` are native object handles with no
addressable fields, so the empty spec is the complete answer. `ByteRecord`,
`ComliMessage`, and `PidType` are declared system records that builtin
signatures name while no transcribed field table exists. The name is still a
declared datatype, so `SL-V020` stays silent and an argument of that type
matches its parameter. A field access through such a type is unknown rather than
provably absent, so no rule reports it.

The journal and event semantic facts read these record tables directly.
`JChannelType.Status` supplies the channel status field offset, and the event
queue output layout uses `EventQueueItem` with its `Time` field expanded into
two integer components, `Date` and `Time`, plus the separate `OverFlow` boolean
output of `GetFirstEventMgrQue`.

## How validation uses the facts

```mermaid
flowchart TB
    F["builtins/functions.py<br/>documented signature"] --> A["validation/builtins.py<br/>_adapt, cached"]
    A --> V["BuiltinFunction<br/>min_args, max_args, parameters"]
    V --> R1["arity check"]
    V --> R2["output argument must be writable"]
    V --> R3["argument type compatibility"]
    V --> R6["a procedure used as a value"]
    V --> R7["a function result as a statement"]
    REC["builtins/records.py<br/>field specs"] --> TG["validation/type_graph.py"]
    TG --> R4["dotted field resolution"]
    TG --> R5["leaf path expansion"]
```

The validator adapts the documented signature into:

- `min_args`: the count of leading required parameters;
- `max_args`: the total parameter count;
- `parameters`: the documented direction and datatype, used by the argument
  direction and argument type rules;
- `kind`: `function` or `procedure`, read by the value-position and
  statement-position rules;
- `return_rules`: argument-dependent result types, read by expression typing;
- parameter `permitted_types`, `collection_role`, and `effects`, carried
  unchanged from the language facts.

The adaptation is cached per documented signature. A written position is derived
from the parameter direction, so the validator view keeps no second copy of it.

An unknown call name has no signature, so the arity, argument-direction, and
argument-datatype rules are skipped: the callee may be a user function defined
elsewhere. The catalogue availability facts keep that name unresolved rather
than definitively unknown, because configuration can add registrations beyond
the universal table. A string literal in an argument position is rejected
(`SL-V015`) unless the resolved signature documents an `in` parameter of a
string datatype at that position, as `LoggedIn` does for its user name. An
unknown callee documents no such parameter, so its literal stays rejected.

`builtin_datatype_typo` suggests a builtin datatype name when a custom datatype
string is within a bounded edit distance of exactly one builtin. It never fires
for an exact match, which is already normalized to `ScalarDatatype` by
`Variable`.

## Public surface

| Name | Meaning |
| --- | --- |
| `BUILTIN_FUNCTIONS` | Read-only mapping from canonical name to signature |
| `BUILTIN_ALIASES` | Read-only mapping from alias to canonical name |
| `CATALOGUE_META` | Read-only generated header metadata |
| `CATALOGUE_AVAILABILITY` | Universal completeness and configuration-bound availability facts |
| `BuiltinFunction` | Signature value object |
| `BuiltinParameter` | Parameter value object |
| `BuiltinReturnRule` | Argument-dependent return rule value object |
| `BuiltinKind`, `BuiltinDirection`, `BuiltinSorting`, `BuiltinOwnership` | Annotation aliases for signature fields |
| `BuiltinArgumentEffect`, `BuiltinCollectionRole` | Annotation aliases for parameter effects and collection roles |
| `BuiltinAvailability` | Catalogue availability value object |
| `BuiltinNameResolution`, `BuiltinNameStatus` | Call-name classification result and status |
| `classify_builtin_call(name, ...)` | Classify a name as known, configuration-bound, unresolved, or unknown |
| `get_function_signature(name)` | Resolve a name or alias |
| `is_builtin_function(name)` | Membership test |
| `CORE_STRING_OPERATIONS`, `get_string_operation(name)` | Confirmed core string operation table and lookup |
| `StringValue`, `StringOperationOutcome` | String value state and operation result with separate status and effects |
| `StringOperationSpec`, `StringOperationArgument` | String operation metadata value objects |
| `StringArgumentEffect`, `StringStatusEffect` | Separate argument and status effects |
| `StringOperationKind` | Confirmed core operation family enum |
| `STRING_CAPACITIES`, `string_capacity(datatype)` | Default byte capacities and lookup |
| `STRING_STATUS_SUCCESS`, `STRING_STATUS_INVALID`, `STRING_STATUS_RANGE`, `STRING_STATUS_TRUNCATED` | Confirmed string status codes |
| `BUILTIN_RECORD_SPECS` | Read-only record field tables |
| `BUILTIN_DECLARED_DATATYPE_NAMES` | Declared builtin datatype names |
| `OPAQUE_BUILTIN_RECORD_NAMES` | Opaque handle names |
| `FIELDLESS_BUILTIN_RECORD_NAMES` | Fieldless names |
| `BuiltinFieldSpec` | Field spec type |

## Adding a builtin

1. Add the entry to `scripts/builtin_catalogue_source.json`, not to
   `catalogue.json`.
2. Record its source in the source file's metadata. A signature without a
   reproducible source is not accepted. See the public tree rule in
   `AGENTS.md`.
3. Run the generator.
4. Run `python scripts/gen_builtin_catalogue.py --check`.
5. Add a fixture that calls the builtin and a test for the arity and argument
   behaviour.
6. Update this document if the counts or the provenance rules change.

The generator rejects a parameter or return datatype that is not a scalar, a
declared builtin record, or `AnyType`. A signature cannot name a type the
validator would never resolve, which is how a name such as `ComliMessage` has to
be declared before a signature may use it.

For a record type, add its ordered field list to `records.py` and add a test
that resolves at least one dotted path through it. A declared system record whose
field table is not transcribed gets an empty spec instead, which keeps the name
declared while leaving field resolution unknown.

## Tests that pin builtins

| Test | What it protects |
| --- | --- |
| `tests/builtins/` | Catalogue freshness, signature shape, availability, and string facts |
| `tests/builtins/test_strings.py` | Confirmed string operations, cursor facts, statuses, and separate effects |
| `tests/parser/test_validation_types.py` | Argument type, return-rule inference, and arity rules |
| `tests/parser/test_validation_rules.py` | Builtin call rules |
| `tests/parser/test_parser_core_ast_model.py` | Datatype normalization |
