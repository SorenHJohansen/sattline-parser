Fixed `referenced_boundary` failing closed on real-world projects:

- Builtin definitions (owner `<builtin>`) are synthetic and stable across runs. They are now skipped like own-unit targets instead of raising `KeyError` when the project lookup fails.
- Field and parameter targets that are children of an exported definition (marked by a `TypeDef:` path segment) are now skipped. Their signatures are already covered by the parent record type or module type's exported `DeclarationSignature`, which includes `FieldSignature` and `FormalSignature` entries for every child. Previously they were added to `boundary_keys` but could not be represented in the exported pool, causing thousands of false missing keys.
- The `AnyType` generic is now recognized as a builtin type owner in `_find_type_owner`, matching the validation layer's existing `is_anytype_datatype` handling. Previously module type formals typed `AnyType` resolved to `UNKNOWN`, marking the parent definition untrusted.
- Renamed `_BUILTIN_DEFINITION_OWNER` to `BUILTIN_DEFINITION_OWNER` (public) so it can be imported across modules within the package.
