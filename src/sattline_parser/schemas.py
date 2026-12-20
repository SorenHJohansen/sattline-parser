"""Authoritative JSON Schema documents for the CLI payload contract.

Each CLI JSON payload carries a versioned ``schema`` id.  This module maps every
id in :data:`SCHEMAS` to a self-contained JSON Schema document that describes
the shape the CLI currently emits for that id.  The documents are public,
versioned API: additive changes to a payload belong in a compatible schema,
while breaking changes require a new schema version prefix.

The registry is intentionally built from plain Python data so importing it does
not load the parser, validation, or project layers.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from ._json_types import JsonObject, JsonValue

__all__ = [
    "SCHEMAS",
    "SCHEMA_IDS",
    "SCHEMA_PREFIX",
    "SCHEMA_REGISTRY",
    "schema_document",
    "schema_ids",
]

SCHEMA_PREFIX = "sattline.v1"

_SCHEMA_ORDER: tuple[str, ...] = (
    "version",
    "check",
    "parse",
    "query",
    "search",
    "review",
    "project",
    "project.partial",
    "facts",
    "contract",
    "graphics",
    "decode",
    "diff",
    "corpus",
    "rules",
)

#: Schema ids in the authoritative ``version --json`` order.
SCHEMAS: dict[str, str] = {name: f"{SCHEMA_PREFIX}.{name}" for name in _SCHEMA_ORDER}
SCHEMA_IDS: tuple[str, ...] = tuple(SCHEMAS.values())

_JSON_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
_ID_PREFIX = "urn:sattline:schema:"

_ENCODINGS = ("plain", "compressed", "coded")
_MODES = ("draft", "official")
_QUERY_KINDS = (
    "symbols",
    "references",
    "writers",
    "callers",
    "graph-objects",
    "interact-objects",
    "sequences",
)
_PROJECT_QUERY_KINDS = ("definitions", "references", "calls", "accesses", "instances", "mappings")
_FACT_FAMILIES = (
    "storage-inventory",
    "semantic-facts",
    "journal-facts",
    "event-facts",
    "call-arguments",
    "parameter-bindings",
)
_OUTCOME_KINDS = ("resolved", "unresolved", "ambiguous", "inherited", "unproven")
_RULE_SCOPES = ("declarations", "code", "sfc", "mappings", "project")
_RULE_STATUSES = ("active", "retired", "unimplemented")
_REVIEW_KINDS = (
    "module",
    "module_instance",
    "equation",
    "sequence",
    "step",
    "transition",
    "subsequence",
    "substep",
    "statement",
    "expression",
    "comment",
    "literal",
)


def _string_list(values: Sequence[str]) -> list[JsonValue]:
    items: list[JsonValue] = []
    for value in values:
        items.append(value)
    return items


def _schema_list(values: Sequence[JsonObject]) -> list[JsonValue]:
    items: list[JsonValue] = []
    for value in values:
        items.append(value)
    return items


def _type(*names: str) -> JsonObject:
    return {"type": _string_list(names)}


def _string(*, description: str | None = None) -> JsonObject:
    schema: JsonObject = {"type": "string"}
    if description is not None:
        schema["description"] = description
    return schema


def _nullable_string() -> JsonObject:
    return {"type": _string_list(("string", "null"))}


def _integer(*, minimum: int | None = None) -> JsonObject:
    schema: JsonObject = {"type": "integer"}
    if minimum is not None:
        schema["minimum"] = minimum
    return schema


def _nullable_integer() -> JsonObject:
    return {"type": _string_list(("integer", "null"))}


def _boolean() -> JsonObject:
    return {"type": "boolean"}


def _nullable_boolean() -> JsonObject:
    return {"type": _string_list(("boolean", "null"))}


def _enum(values: Sequence[str]) -> JsonObject:
    return {"type": "string", "enum": _string_list(values)}


def _const(value: JsonValue) -> JsonObject:
    return {"const": value}


def _ref(name: str) -> JsonObject:
    return {"$ref": f"#/$defs/{name}"}


def _nullable(schema: JsonObject) -> JsonObject:
    return {"anyOf": _schema_list((schema, {"type": "null"}))}


def _array(items: JsonObject) -> JsonObject:
    return {"type": "array", "items": items}


def _object(
    properties: JsonObject | None = None,
    *,
    required: Sequence[str] = (),
    additional: JsonValue = True,
    any_of: Sequence[JsonObject] | None = None,
    description: str | None = None,
) -> JsonObject:
    schema: JsonObject = {"type": "object"}
    if description is not None:
        schema["description"] = description
    if properties is not None:
        schema["properties"] = properties
    if required:
        schema["required"] = _string_list(required)
    if additional is not True:
        schema["additionalProperties"] = additional
    if any_of is not None:
        schema["anyOf"] = _schema_list(any_of)
    return schema


def _map_of(values: JsonObject) -> JsonObject:
    return {"type": "object", "additionalProperties": values}


def _any_value(description: str | None = None) -> JsonObject:
    schema: JsonObject = {}
    if description is not None:
        schema["description"] = description
    return schema


def _variant(required: Sequence[str], *, properties: JsonObject | None = None) -> JsonObject:
    variant: JsonObject = {"required": _string_list(required)}
    if properties is not None:
        variant["properties"] = properties
    return variant


def _common_defs() -> JsonObject:
    defs: JsonObject = {}

    defs["source_span"] = _object(
        {
            "start": _integer(),
            "end": _integer(),
            "line": _integer(),
            "column": _integer(),
        },
        required=("start", "end", "line", "column"),
    )

    defs["outcome_origin"] = _object(
        {
            "owner": _nullable_string(),
            "library": _nullable_string(),
            "unit": _nullable_string(),
            "target": _nullable_string(),
            "path": _array(_string()),
            "span": _nullable(_ref("source_span")),
        },
        required=("owner", "library", "unit", "target", "path", "span"),
    )
    defs["outcome_storage"] = _object(
        {
            "owner": _nullable_string(),
            "library": _nullable_string(),
            "unit": _nullable_string(),
            "module_path": _array(_string()),
            "segments": _array(_string()),
            "field_offset": _array(_string()),
        },
        required=("owner", "library", "unit", "module_path", "segments", "field_offset"),
    )
    defs["outcome_candidate"] = _object(
        {
            "target": _string(),
            "owner": _nullable_string(),
            "library": _nullable_string(),
            "unit": _nullable_string(),
            "definition_key": _nullable_string(),
            "path": _array(_string()),
            "span": _nullable(_ref("source_span")),
        },
        required=("target", "owner", "library", "unit", "definition_key", "path", "span"),
    )
    defs["outcome_link"] = _object(
        {
            "target": _nullable_string(),
            "source_path": _array(_string()),
            "source_kind": _nullable_string(),
            "owner": _nullable_string(),
            "caller": _nullable_string(),
            "library": _nullable_string(),
            "unit": _nullable_string(),
            "occurrence": _nullable_integer(),
            "selected": _nullable_boolean(),
            "field_offset": _array(_string()),
            "span": _nullable(_ref("source_span")),
            "storage": _nullable(_ref("outcome_storage")),
        },
        required=(
            "target",
            "source_path",
            "source_kind",
            "owner",
            "caller",
            "library",
            "unit",
            "occurrence",
            "selected",
            "field_offset",
            "span",
            "storage",
        ),
    )
    defs["resolution_outcome"] = _object(
        {
            "kind": _enum(_OUTCOME_KINDS),
            "reason": _string(description="Closed OutcomeReason vocabulary member."),
            "target": _nullable_string(),
            "owner": _nullable_string(),
            "unit": _nullable_string(),
            "library": _nullable_string(),
            "candidates": _array(_ref("outcome_candidate")),
            "inherited_from": _nullable(_ref("outcome_origin")),
            "path": _array(_string()),
            "field": _nullable_string(),
            "span": _nullable(_ref("source_span")),
            "scope": _nullable_string(),
            "datatype": _nullable_string(),
            "const": _nullable_boolean(),
            "state": _nullable_boolean(),
            "writable": _nullable_boolean(),
            "alias_depth": _nullable_integer(),
            "detail": _nullable_string(),
            "alias_chain": _array(_ref("outcome_link")),
            "source_storage": _nullable(_ref("outcome_storage")),
            "provenance": _array(_ref("outcome_origin")),
        },
        required=(
            "kind",
            "reason",
            "target",
            "owner",
            "unit",
            "library",
            "candidates",
            "inherited_from",
            "path",
            "field",
            "span",
            "scope",
            "datatype",
            "const",
            "state",
            "writable",
            "alias_depth",
            "detail",
            "alias_chain",
            "source_storage",
            "provenance",
        ),
    )

    defs["finding"] = _object(
        {
            "severity": _enum(("error", "warning")),
            "message": _string(),
            "rule": _string(),
            "file": _nullable_string(),
            "line": _nullable_integer(),
            "column": _nullable_integer(),
            "start": _nullable_integer(),
            "end": _nullable_integer(),
            "hint": _nullable_string(),
            "source_line": _nullable_string(),
        },
        required=(
            "severity",
            "message",
            "rule",
            "file",
            "line",
            "column",
            "start",
            "end",
            "hint",
            "source_line",
        ),
    )
    defs["finding_counts"] = _object(
        {
            "error": _integer(minimum=0),
            "warning": _integer(minimum=0),
        },
        required=("error",),
    )
    defs["project_unresolved_fact"] = _object(
        {
            "owner": _string(),
            "program": _string(),
            "library": _nullable_string(),
            "file": _nullable_string(),
            "source": _nullable_string(),
            "path": _nullable_string(),
            "declared_in": _nullable_string(),
            "dependency": _string(),
            "span": _nullable(_ref("source_span")),
            "line": _nullable_integer(),
            "column": _nullable_integer(),
            "outcome": _ref("resolution_outcome"),
        },
        required=(
            "owner",
            "program",
            "library",
            "file",
            "source",
            "path",
            "declared_in",
            "dependency",
            "span",
            "line",
            "column",
            "outcome",
        ),
    )
    defs["fact_row"] = _object(
        {
            "family": _enum(_FACT_FAMILIES),
            "kind": _string(),
            "owner": _nullable_string(),
            "program": _nullable_string(),
            "library": _nullable_string(),
            "source": _nullable_string(),
            "file": _nullable_string(),
            "span": _nullable(_ref("source_span")),
            "line": _nullable_integer(),
            "column": _nullable_integer(),
            "outcome": _nullable(_ref("resolution_outcome")),
        },
        required=(
            "family",
            "kind",
            "owner",
            "program",
            "library",
            "source",
            "file",
            "span",
            "line",
            "column",
            "outcome",
        ),
    )
    defs["search_pattern"] = _object(
        {
            "node": _string(),
            "fields": _map_of(_ref("field_constraint")),
        },
        required=("node", "fields"),
    )
    defs["field_constraint"] = {
        "anyOf": _schema_list(
            (
                _type("boolean", "integer", "number", "string", "null"),
                _ref("search_pattern"),
                _object({"length": _integer(minimum=0)}, required=("length",)),
                _object(
                    {"items": _array(_ref("field_constraint"))},
                    required=("items",),
                ),
            )
        )
    }
    defs["review_row"] = _object(
        {
            "kind": _enum(_REVIEW_KINDS),
            "module_path": _nullable_string(),
            "name": _nullable_string(),
            "line": _nullable_integer(),
            "column": _nullable_integer(),
            "start": _nullable_integer(),
            "end": _nullable_integer(),
            "source": _nullable_string(),
            "written": _nullable_string(),
            "clamped": _nullable_boolean(),
            "comments": _array(_string()),
            "detail": _nullable(_map_of(_any_value())),
        },
        required=(
            "kind",
            "module_path",
            "name",
            "line",
            "column",
            "start",
            "end",
            "source",
            "written",
            "clamped",
            "comments",
            "detail",
        ),
    )
    return defs


_COMMON_DEFS: JsonObject = _common_defs()


def _contract_defs() -> JsonObject:
    defs: JsonObject = {}
    defs["contract_unresolved_group"] = _object(
        {
            "reason": _string(),
            "count": _integer(minimum=0),
        },
        required=("reason", "count"),
    )
    defs["contract_outcome_count"] = _object(
        {
            "kind": _string(),
            "reason": _string(),
            "count": _integer(minimum=0),
        },
        required=("kind", "reason", "count"),
    )
    defs["contract_summary"] = _object(
        {
            "outcomes": _array(_ref("contract_outcome_count")),
            "unresolved_by_reason": _array(_ref("contract_unresolved_group")),
            "unresolved_total": _integer(minimum=0),
            "unresolved_shown": _integer(minimum=0),
            "unresolved_truncated": _boolean(),
            "budget_exhausted": _boolean(),
        },
        required=(
            "outcomes",
            "unresolved_by_reason",
            "unresolved_total",
            "unresolved_shown",
            "unresolved_truncated",
            "budget_exhausted",
        ),
    )
    defs["contract_formal"] = _object(
        {
            "name": _string(),
            "datatype": _nullable_string(),
            "direction": _enum(("input", "output", "inout", "unproven")),
            "access": _enum(("read", "write", "read-write", "unproven", "no-evidence")),
            "initializer": _any_value(),
            "has_default": _boolean(),
            "const": _nullable_boolean(),
            "state": _nullable_boolean(),
            "modifiers": _array(_string()),
            "span": _nullable(_ref("source_span")),
            "generated": _boolean(),
            "owner": _nullable_string(),
            "definition_key": _nullable_string(),
            "record_shape": _nullable_string(),
            "binding": _ref("resolution_outcome"),
        },
        required=(
            "name",
            "datatype",
            "direction",
            "access",
            "initializer",
            "has_default",
            "const",
            "state",
            "modifiers",
            "span",
            "generated",
            "owner",
            "definition_key",
            "record_shape",
            "binding",
        ),
    )
    defs["contract_variable"] = _object(
        {
            "name": _string(),
            "datatype": _nullable_string(),
            "is_global": _boolean(),
            "access": _enum(("read", "write", "read-write", "unproven", "no-evidence")),
            "initializer": _any_value(),
            "has_default": _boolean(),
            "const": _nullable_boolean(),
            "state": _nullable_boolean(),
            "opsave": _boolean(),
            "modifiers": _array(_string()),
            "span": _nullable(_ref("source_span")),
            "generated": _boolean(),
            "owner": _nullable_string(),
            "definition_key": _nullable_string(),
            "record_shape": _nullable_string(),
        },
        required=(
            "name",
            "datatype",
            "is_global",
            "access",
            "initializer",
            "has_default",
            "const",
            "state",
            "opsave",
            "modifiers",
            "span",
            "generated",
            "owner",
            "definition_key",
            "record_shape",
        ),
    )
    defs["contract_mapping"] = _object(
        {
            "target_name": _string(),
            "formal_name": _nullable_string(),
            "occurrence_index": _integer(minimum=0),
            "selected": _boolean(),
            "extra": _boolean(),
            "formals_known": _boolean(),
            "source_kind": _enum(("variable", "literal", "global")),
            "source_path": _array(_string()),
            "source_literal": _any_value(),
            "literal_value": _any_value(),
            "target_datatype": _nullable_string(),
            "declaring_module": _string(),
            "caller_module": _string(),
            "field_offset": _array(_string()),
            "source_text": _nullable_string(),
            "outcome": _ref("resolution_outcome"),
            "source_storage": _nullable(_ref("outcome_storage")),
            "alias_paths": _array(_array(_string())),
        },
        required=(
            "target_name",
            "formal_name",
            "occurrence_index",
            "selected",
            "extra",
            "formals_known",
            "source_kind",
            "source_path",
            "source_literal",
            "literal_value",
            "target_datatype",
            "declaring_module",
            "caller_module",
            "field_offset",
            "source_text",
            "outcome",
            "source_storage",
            "alias_paths",
        ),
    )
    defs["contract_binding"] = _object(
        {
            "formal_name": _string(),
            "formal_datatype": _nullable_string(),
            "position": _integer(),
            "source_kind": _enum(("variable", "literal", "global")),
            "source_text": _nullable_string(),
            "source_storage": _nullable(_ref("outcome_storage")),
            "source_datatype": _nullable_string(),
            "literal_value": _any_value(),
            "alias_depth": _integer(minimum=0),
            "alias_paths": _array(_array(_string())),
            "outcome": _ref("resolution_outcome"),
        },
        required=(
            "formal_name",
            "formal_datatype",
            "position",
            "source_kind",
            "source_text",
            "source_storage",
            "source_datatype",
            "literal_value",
            "alias_depth",
            "alias_paths",
            "outcome",
        ),
    )
    defs["contract_call_argument"] = _object(
        {
            "position": _integer(),
            "kind": _enum(("literal", "variable", "expression")),
            "datatype": _nullable_string(),
            "direction": _nullable_string(),
            "literal": _any_value(),
            "reference_key": _nullable_string(),
            "text": _nullable_string(),
            "span": _nullable(_ref("source_span")),
        },
        required=("position", "kind", "datatype", "direction", "literal", "reference_key", "text", "span"),
    )
    defs["contract_call"] = _object(
        {
            "name": _string(),
            "target": _nullable_string(),
            "call_kind": _enum(("function", "procedure", "unknown")),
            "owner": _string(),
            "program": _string(),
            "file": _nullable_string(),
            "library": _nullable_string(),
            "source": _string(),
            "module_path": _array(_string()),
            "instance_path": _array(_string()),
            "span": _nullable(_ref("source_span")),
            "outcome": _ref("resolution_outcome"),
            "arguments": _array(_ref("contract_call_argument")),
        },
        required=(
            "name",
            "target",
            "call_kind",
            "owner",
            "program",
            "file",
            "library",
            "source",
            "module_path",
            "instance_path",
            "span",
            "outcome",
            "arguments",
        ),
    )
    defs["contract_child"] = _object(
        {
            "owner": _nullable_string(),
            "path": _array(_string()),
            "name": _string(),
            "kind": _string(),
            "moduletype_name": _nullable_string(),
            "moduletype_owner": _nullable_string(),
            "span": _nullable(_ref("source_span")),
            "outcome": _ref("resolution_outcome"),
            "bindings": _array(_ref("contract_binding")),
            "calls": _array(_ref("contract_call")),
        },
        required=(
            "owner",
            "path",
            "name",
            "kind",
            "moduletype_name",
            "moduletype_owner",
            "span",
            "outcome",
            "bindings",
            "calls",
        ),
    )
    defs["contract_unresolved"] = _object(
        {
            "kind": _string(),
            "path": _array(_string()),
            "owner": _nullable_string(),
            "program": _nullable_string(),
            "outcome": _ref("resolution_outcome"),
            "detail": _nullable_string(),
            "span": _nullable(_ref("source_span")),
        },
        required=("kind", "path", "owner", "program", "outcome", "detail", "span"),
    )
    return defs


def _project_defs() -> JsonObject:
    defs: JsonObject = {}
    unresolved_reason = _enum(
        (
            "no-selected-owner",
            "private-definition",
            "unknown-field",
            "unknown-datatype",
            "unknown-rule",
            "module-type-cycle",
        )
    )
    storage_unresolved_reason = _enum(
        (
            "unknown-module-type",
            "private-module-type",
            "module-type-cycle",
            "parameter-unresolved",
            "source-unresolved",
            "unknown-datatype",
            "unknown-field",
            "record-cycle",
            "unmodeled-record",
            "expansion-limit",
        )
    )
    defs["project_executing_system"] = _object(
        {
            "kind": _string(),
            "name": _string(),
            "download": _nullable_string(),
        },
        required=("kind", "name", "download"),
    )
    defs["project_program_row"] = _object(
        {
            "name": _string(),
            "code": _nullable_string(),
            "graphics": _nullable_string(),
            "deps": _nullable_string(),
            "distribution": _nullable_string(),
            "sidecar": _enum(("absent", "empty", "present")),
            "dependencies": _array(_string()),
            "source": _nullable_string(),
            "library": _nullable_string(),
            "resolved_base": _nullable_string(),
            "has_executing_system": _nullable_boolean(),
            "executing_systems": _array(_ref("project_executing_system")),
        },
        required=(
            "name",
            "code",
            "graphics",
            "deps",
            "distribution",
            "sidecar",
            "dependencies",
            "source",
            "library",
            "resolved_base",
            "has_executing_system",
            "executing_systems",
        ),
    )
    defs["project_edge_row"] = _object(
        {
            "from": _string(),
            "to": _string(),
        },
        required=("from", "to"),
    )
    defs["project_diagnostic_row"] = _object(
        {
            "kind": _enum(
                (
                    "sidecar-missing",
                    "sidecar-elsewhere",
                    "sidecar-empty",
                    "sidecar-family-mismatch",
                    "folded-name-collision",
                    "alias-declarations-unused",
                    "skipped-file",
                    "companion-family-mismatch",
                    "graphics-missing",
                )
            ),
            "program": _string(),
            "detail": _string(),
            "path": _nullable_string(),
        },
        required=("kind", "program", "detail", "path"),
    )
    defs["project_validation_row"] = _object(
        {
            "program": _string(),
            "code": _string(),
            "message": _string(),
            "line": _nullable_integer(),
            "column": _nullable_integer(),
            "file": _nullable_string(),
            "library": _nullable_string(),
            "source": _nullable_string(),
        },
        required=("program", "code", "message", "line", "column", "file", "library", "source"),
    )
    defs["project_storage_identity"] = _object(
        {
            "owner": _string(),
            "module_path": _array(_string()),
            "folded_segments": _array(_string()),
            "field_offset": _object({"folded_segments": _array(_string())}, required=("folded_segments",)),
        },
        required=("owner", "module_path", "folded_segments", "field_offset"),
    )
    defs["project_binding_row"] = _object(
        {
            "program": _nullable_string(),
            "instance_path": _array(_string()),
            "display_path": _string(),
            "formal_name": _string(),
            "formal_datatype": _nullable_string(),
            "position": _integer(),
            "source_kind": _enum(("variable", "literal", "global")),
            "source_text": _nullable_string(),
            "source_storage": _nullable(_ref("project_storage_identity")),
            "source_datatype": _nullable_string(),
            "literal_value": _any_value(),
            "status": _enum(("resolved", "literal_conversion", "type_mismatch", "unresolved", "unproven", "stale")),
            "reason": _string(),
            "unresolved_reason": _nullable_string(),
            "alias_depth": _integer(minimum=0),
        },
        required=(
            "program",
            "instance_path",
            "display_path",
            "formal_name",
            "formal_datatype",
            "position",
            "source_kind",
            "source_text",
            "source_storage",
            "source_datatype",
            "literal_value",
            "status",
            "reason",
            "unresolved_reason",
            "alias_depth",
        ),
    )
    defs["project_definition_row"] = _object(
        {
            "key": _string(),
            "owner": _string(),
            "program": _string(),
            "namespace": _enum(("datatype", "moduletype", "program", "variable", "parameter", "field")),
            "name": _string(),
            "kind": _enum(("program", "datatype", "moduletype", "parameter", "variable", "field")),
            "datatype": _nullable_string(),
            "module_path": _array(_string()),
            "display_path": _string(),
            "field_path": _array(_string()),
            "file": _nullable_string(),
            "library": _nullable_string(),
            "source": _string(),
            "line": _nullable_integer(),
            "column": _nullable_integer(),
            "initializer": _any_value(),
            "modifiers": _array(_string()),
        },
        required=(
            "key",
            "owner",
            "program",
            "namespace",
            "name",
            "kind",
            "datatype",
            "module_path",
            "display_path",
            "field_path",
            "file",
            "library",
            "source",
            "line",
            "column",
            "initializer",
            "modifiers",
        ),
    )
    defs["project_reference_row"] = _object(
        {
            "owner": _string(),
            "program": _string(),
            "source": _string(),
            "file": _nullable_string(),
            "library": _nullable_string(),
            "kind": _enum(("program", "datatype", "moduletype", "parameter", "variable", "field")),
            "text": _string(),
            "name": _string(),
            "state": _nullable_string(),
            "access_role": _enum(
                (
                    "read",
                    "write",
                    "read-write",
                    "output-argument",
                    "mapping-target",
                    "mapping-source",
                    "state-read",
                    "graphics-reference",
                )
            ),
            "line": _integer(),
            "column": _integer(),
            "length": _integer(minimum=0),
            "module_path": _array(_string()),
            "module_context": _string(),
            "target_key": _nullable_string(),
            "unresolved_reason": _nullable(unresolved_reason),
            "origin": _enum(("source", "graphics")),
        },
        required=(
            "owner",
            "program",
            "source",
            "file",
            "library",
            "kind",
            "text",
            "name",
            "state",
            "access_role",
            "line",
            "column",
            "length",
            "module_path",
            "module_context",
            "target_key",
            "unresolved_reason",
            "origin",
        ),
    )
    defs["project_tree_node_row"] = _object(
        {
            "owner": _string(),
            "kind": _enum(("root", "module", "frame", "moduletype", "record", "instance", "definition")),
            "name": _string(),
            "path": _array(_string()),
            "display_path": _string(),
            "parent_path": _nullable(_array(_string())),
            "origin": _string(),
            "definition_key": _nullable_string(),
            "target_key": _nullable_string(),
        },
        required=(
            "owner",
            "kind",
            "name",
            "path",
            "display_path",
            "parent_path",
            "origin",
            "definition_key",
            "target_key",
        ),
    )
    defs["project_instance_row"] = _object(
        {
            "unit": _string(),
            "program": _string(),
            "library": _nullable_string(),
            "file": _nullable_string(),
            "source": _string(),
            "path": _array(_string()),
            "display_path": _string(),
            "kind": _enum(("program", "module", "frame", "module_type")),
            "name": _string(),
            "parent_path": _nullable(_array(_string())),
            "moduletype_name": _nullable_string(),
            "moduletype_key": _nullable_string(),
            "moduletype_owner": _nullable_string(),
            "status": _enum(("resolved", "unknown-module-type", "private-module-type", "module-type-cycle")),
            "unresolved_reason": _nullable(storage_unresolved_reason),
            "parameter_bindings": _array(_ref("project_binding_row")),
            "span": _nullable(_ref("source_span")),
            "line": _nullable_integer(),
            "column": _nullable_integer(),
        },
        required=(
            "unit",
            "program",
            "library",
            "file",
            "source",
            "path",
            "display_path",
            "kind",
            "name",
            "parent_path",
            "moduletype_name",
            "moduletype_key",
            "moduletype_owner",
            "status",
            "unresolved_reason",
            "parameter_bindings",
            "span",
            "line",
            "column",
        ),
    )
    defs["project_access_row"] = _object(
        {
            "owner": _string(),
            "program": _string(),
            "source": _string(),
            "file": _nullable_string(),
            "library": _nullable_string(),
            "module_path": _array(_string()),
            "module_context": _string(),
            "kind": _enum(("program", "datatype", "moduletype", "parameter", "variable", "field")),
            "text": _string(),
            "state": _nullable_string(),
            "role": _enum(
                (
                    "read",
                    "write",
                    "read-write",
                    "output-argument",
                    "mapping-target",
                    "mapping-source",
                    "state-read",
                    "graphics-reference",
                )
            ),
            "mode": _enum(("read", "write", "read-write")),
            "line": _integer(),
            "column": _integer(),
            "length": _integer(minimum=0),
            "target_key": _nullable_string(),
            "unresolved_reason": _nullable(unresolved_reason),
            "origin": _enum(("source", "graphics")),
        },
        required=(
            "owner",
            "program",
            "source",
            "file",
            "library",
            "module_path",
            "module_context",
            "kind",
            "text",
            "state",
            "role",
            "mode",
            "line",
            "column",
            "length",
            "target_key",
            "unresolved_reason",
            "origin",
        ),
    )
    instantiation_status = _enum(("resolved", "unresolved-missing", "unresolved-private", "cycle"))
    defs["instantiation_node_row"] = _object(
        {
            "key": _string(),
            "kind": _enum(("program", "module-type", "module", "frame", "instance")),
            "name": _string(),
            "owner": _string(),
            "program": _string(),
            "definition_key": _nullable_string(),
            "module_path": _array(_string()),
            "display_path": _string(),
            "span": _nullable(_ref("source_span")),
            "line": _nullable_integer(),
            "column": _nullable_integer(),
            "status": instantiation_status,
            "unresolved_reason": _nullable(unresolved_reason),
            "moduletype_name": _nullable_string(),
            "moduletype_owner": _nullable_string(),
            "parameter_bindings": _array(_ref("project_binding_row")),
            "library": _nullable_string(),
            "file": _nullable_string(),
            "source": _nullable_string(),
        },
        required=(
            "key",
            "kind",
            "name",
            "owner",
            "program",
            "definition_key",
            "module_path",
            "display_path",
            "span",
            "line",
            "column",
            "status",
            "unresolved_reason",
            "moduletype_name",
            "moduletype_owner",
            "parameter_bindings",
            "library",
            "file",
            "source",
        ),
    )
    defs["instantiation_edge_row"] = _object(
        {
            "source_key": _string(),
            "target_key": _nullable_string(),
            "owner": _string(),
            "program": _string(),
            "instance_name": _string(),
            "moduletype_name": _string(),
            "module_name": _nullable_string(),
            "module_path": _array(_string()),
            "display_path": _string(),
            "resolved": _boolean(),
            "status": instantiation_status,
            "unresolved_reason": _nullable(unresolved_reason),
            "cycle": _boolean(),
            "span": _nullable(_ref("source_span")),
            "line": _nullable_integer(),
            "column": _nullable_integer(),
        },
        required=(
            "source_key",
            "target_key",
            "owner",
            "program",
            "instance_name",
            "moduletype_name",
            "module_name",
            "module_path",
            "display_path",
            "resolved",
            "status",
            "unresolved_reason",
            "cycle",
            "span",
            "line",
            "column",
        ),
    )
    defs["instantiation_unresolved_row"] = _object(
        {
            "path": _array(_string()),
            "name": _string(),
            "moduletype_name": _nullable_string(),
            "reason": _string(),
            "span": _nullable(_ref("source_span")),
            "owner": _nullable_string(),
            "program": _nullable_string(),
            "detail": _nullable_string(),
        },
        required=("path", "name", "moduletype_name", "reason", "span", "owner", "program", "detail"),
    )
    defs["instantiation_graph"] = _object(
        {
            "roots": _array(_string()),
            "nodes": _array(_ref("instantiation_node_row")),
            "edges": _array(_ref("instantiation_edge_row")),
            "unresolved": _array(_ref("instantiation_unresolved_row")),
        },
        required=("nodes", "edges", "unresolved"),
    )
    defs["project_partial_error"] = _object(
        {
            "program": _string(),
            "message": _string(),
            "dependency": _nullable_string(),
            "path": _nullable_string(),
            "source_line": _nullable_string(),
        },
        required=("program", "message", "dependency", "path", "source_line"),
    )
    defs["project_partial_target"] = {
        "anyOf": _schema_list(
            (
                _object(
                    {
                        "target": _string(),
                        "ok": _const(True),
                        "programs": _array(_ref("project_program_row")),
                        "diagnostics": _array(_ref("project_diagnostic_row")),
                        "validation": _array(_ref("project_validation_row")),
                    },
                    required=("target", "ok", "programs", "diagnostics", "validation"),
                ),
                _object(
                    {
                        "target": _string(),
                        "ok": _const(False),
                        "error": _nullable(_ref("project_partial_error")),
                    },
                    required=("target", "ok", "error"),
                ),
            )
        )
    }
    return defs


def _document(
    schema_id: str,
    title: str,
    description: str,
    *,
    properties: JsonObject,
    defs: JsonObject | None = None,
    required: Sequence[str] = ("schema",),
    variants: Sequence[JsonObject] | None = None,
) -> JsonObject:
    all_defs: JsonObject = {}
    for name, definition in _COMMON_DEFS.items():
        all_defs[name] = definition
    if defs is not None:
        for name, definition in defs.items():
            all_defs[name] = definition
    document: JsonObject = {
        "$schema": _JSON_SCHEMA_DIALECT,
        "$id": f"{_ID_PREFIX}{schema_id}",
        "title": title,
        "description": description,
        "type": "object",
        "properties": properties,
        "required": _string_list(required),
        "$defs": all_defs,
    }
    if variants is not None:
        document["anyOf"] = _schema_list(variants)
    return document


def _with_schema(schema_id: str, extra: JsonObject) -> JsonObject:
    properties: JsonObject = {"schema": _const(schema_id)}
    for name, value in extra.items():
        properties[name] = value
    return properties


def _version_schema() -> JsonObject:
    schema_id = SCHEMAS["version"]
    properties = _with_schema(
        schema_id,
        {
            "tool": _const("sattline"),
            "version": _string(),
            "commands": _array(_string()),
            "schemas": _map_of(_string()),
        },
    )
    return _document(
        schema_id,
        "sattline version payload",
        "The tool and JSON schema versions, plus the command and schema id tables.",
        properties=properties,
        required=("schema", "tool", "version", "commands", "schemas"),
    )


def _check_schema() -> JsonObject:
    schema_id = SCHEMAS["check"]
    properties = _with_schema(
        schema_id,
        {
            "ok": _boolean(),
            "counts": _ref("finding_counts"),
            "findings": _array(_ref("finding")),
            "files": _array(_string()),
            "resolution": _enum(("closure", "shallow")),
            "partial": _boolean(),
            "unresolved": _array(_ref("project_unresolved_fact")),
            "summary": _const(True),
        },
    )
    variants = (
        _variant(("schema", "ok", "counts", "findings", "files")),
        _variant(
            ("schema", "summary", "counts"),
            properties={"summary": _const(True)},
        ),
    )
    return _document(
        schema_id,
        "sattline check payload",
        "Findings from checking one or more sources, or a JSONL summary object.",
        properties=properties,
        variants=variants,
    )


def _parse_schema() -> JsonObject:
    schema_id = SCHEMAS["parse"]
    structural_counts = _object(
        {
            "module_types": _integer(minimum=0),
            "submodules": _integer(minimum=0),
            "local_variables": _integer(minimum=0),
            "sequences": _integer(minimum=0),
            "equationblocks": _integer(minimum=0),
            "graph_objects": _integer(minimum=0),
            "interact_objects": _integer(minimum=0),
        },
        required=(
            "module_types",
            "submodules",
            "local_variables",
            "sequences",
            "equationblocks",
            "graph_objects",
            "interact_objects",
        ),
    )
    properties = _with_schema(
        schema_id,
        {
            "file": _string(),
            "program": _nullable_string(),
            "name": _string(),
            "encoding": _enum(_ENCODINGS),
            "counts": {
                "anyOf": _schema_list(
                    (
                        structural_counts,
                        _ref("finding_counts"),
                    )
                )
            },
            "ok": _boolean(),
            "findings": _array(_ref("finding")),
            "tree": _any_value("The serialized AST, with composites bounded by --depth."),
            "summary": _const(True),
        },
    )
    variants = (
        _variant(
            ("schema", "file", "program", "name", "encoding", "counts", "ok", "findings"),
            properties={
                "counts": structural_counts,
                "ok": _const(True),
            },
        ),
        _variant(
            ("schema", "file", "tree", "ok", "findings"),
            properties={"ok": _const(True)},
        ),
        _variant(
            ("schema", "file", "ok", "counts", "findings"),
            properties={
                "counts": _ref("finding_counts"),
                "ok": _const(False),
            },
        ),
        _variant(
            ("schema", "summary", "counts"),
            properties={
                "summary": _const(True),
                "counts": _ref("finding_counts"),
            },
        ),
    )
    return _document(
        schema_id,
        "sattline parse payload",
        "The structural summary, AST tree, or parse failure for one unit.",
        properties=properties,
        variants=variants,
    )


def _query_defs() -> JsonObject:
    defs: JsonObject = {}
    defs["query_row"] = _object(
        {
            "kind": _enum(_QUERY_KINDS),
            "name": _string(),
            "detail": _nullable_string(),
            "module": _nullable_string(),
            "line": _nullable_integer(),
            "column": _nullable_integer(),
            "start": _nullable_integer(),
            "end": _nullable_integer(),
        },
        required=("kind", "name", "detail", "module", "line", "column", "start", "end"),
    )
    defs["project_query_row"] = _object(
        {
            "owner": _nullable_string(),
            "program": _nullable_string(),
            "library": _nullable_string(),
            "source": _nullable_string(),
            "file": _nullable_string(),
            "span": _nullable(_ref("source_span")),
            "line": _nullable_integer(),
            "column": _nullable_integer(),
            "outcome": _nullable(_ref("resolution_outcome")),
            "kind": _enum(("definition", "reference", "call", "access", "instance", "mapping")),
        },
        required=(
            "owner",
            "program",
            "library",
            "source",
            "file",
            "span",
            "line",
            "column",
            "outcome",
            "kind",
        ),
    )
    defs["project_query_document"] = _object(
        {
            "schema": _const(SCHEMAS["query"]),
            "mode": _enum(_MODES),
            "what": _enum(_PROJECT_QUERY_KINDS),
            "ok": _boolean(),
            "counts": _ref("finding_counts"),
            "findings": _array(_ref("finding")),
            "rows": _array(_ref("project_query_row")),
        },
        required=("schema", "mode", "what", "ok", "counts", "findings", "rows"),
    )
    return defs


def _query_schema() -> JsonObject:
    schema_id = SCHEMAS["query"]
    defs = _query_defs()
    properties = _with_schema(
        schema_id,
        {
            "file": _string(),
            "mode": _enum(_MODES),
            "what": {"anyOf": _schema_list((_enum(_PROJECT_QUERY_KINDS), {"type": "null"}))},
            "ok": _boolean(),
            "counts": _ref("finding_counts"),
            "findings": _array(_ref("finding")),
            "rows": _array(_any_value()),
            "summary": _const(True),
            "batch": _boolean(),
            "count": _integer(minimum=0),
            "results": _array(_ref("project_query_document")),
        },
    )
    variants = (
        _variant(
            ("schema", "file", "ok", "counts", "findings", "rows"),
            properties={"rows": _array(_ref("query_row"))},
        ),
        _variant(
            ("schema", "mode", "what", "ok", "counts", "findings", "rows"),
            properties={
                "what": _enum(_PROJECT_QUERY_KINDS),
                "rows": _array(_ref("project_query_row")),
            },
        ),
        _variant(
            ("schema", "mode", "batch", "ok", "counts", "findings"),
            properties={"batch": _const(True)},
        ),
        _variant(
            ("schema", "summary", "counts"),
            properties={"summary": _const(True)},
        ),
    )
    return _document(
        schema_id,
        "sattline query payload",
        "One structural query result for a source or loaded project, a batch document, or a JSONL summary.",
        properties=properties,
        defs=defs,
        variants=variants,
    )


def _search_schema() -> JsonObject:
    schema_id = SCHEMAS["search"]
    search_match = _object(
        {
            "owner": _string(),
            "program": _string(),
            "library": _nullable_string(),
            "source": _string(),
            "file": _nullable_string(),
            "module_path": _array(_string()),
            "path": _array(_string()),
            "relation": _string(),
            "node_kind": _string(),
            "span": _nullable(_ref("source_span")),
            "line": _nullable_integer(),
            "column": _nullable_integer(),
            "instance_path": _array(_string()),
            "target": _nullable_string(),
            "outcome": _nullable(_ref("resolution_outcome")),
            "evidence": _map_of(_any_value()),
        },
        required=(
            "owner",
            "program",
            "library",
            "source",
            "file",
            "module_path",
            "path",
            "relation",
            "node_kind",
            "span",
            "line",
            "column",
            "instance_path",
            "target",
            "outcome",
            "evidence",
        ),
    )
    properties = _with_schema(
        schema_id,
        {
            "mode": _enum(_MODES),
            "pattern": _ref("search_pattern"),
            "ok": _boolean(),
            "counts": _ref("finding_counts"),
            "findings": _array(_ref("finding")),
            "rows": _array(search_match),
            "count": _integer(minimum=0),
        },
    )
    return _document(
        schema_id,
        "sattline search payload",
        "Structural pattern matches over loaded project ASTs, or the failure document.",
        properties=properties,
        required=("schema", "mode", "pattern", "ok", "counts", "findings", "rows", "count"),
    )


def _review_schema() -> JsonObject:
    schema_id = SCHEMAS["review"]
    properties = _with_schema(
        schema_id,
        {
            "file": _string(),
            "encoding": _nullable(_enum(_ENCODINGS)),
            "program": _nullable_string(),
            "ok": _boolean(),
            "counts": _ref("finding_counts"),
            "findings": _array(_ref("finding")),
            "rows": _array(_ref("review_row")),
            "summary": _const(True),
        },
    )
    variants = (
        _variant(("schema", "file", "encoding", "program", "ok", "counts", "findings", "rows")),
        _variant(
            ("schema", "summary", "counts"),
            properties={"summary": _const(True)},
        ),
    )
    return _document(
        schema_id,
        "sattline review payload",
        "Compact source-preserving review rows for one unit, or a JSONL summary object.",
        properties=properties,
        variants=variants,
    )


def _project_schema() -> JsonObject:
    schema_id = SCHEMAS["project"]
    defs = _project_defs()
    properties = _with_schema(
        schema_id,
        {
            "mode": _enum(_MODES),
            "programs": _array(_ref("project_program_row")),
            "edges": _array(_any_value("Dependency edges (from/to) or instantiation edges.")),
            "diagnostics": _array(_ref("project_diagnostic_row")),
            "validation": _array(_ref("project_validation_row")),
            "inspect": _enum(
                (
                    "module-tree",
                    "definitions",
                    "references",
                    "instances",
                    "mappings",
                    "accesses",
                    "instantiation",
                )
            ),
            "rows": _array(_any_value()),
            "module_trees": _array(_ref("project_tree_node_row")),
            "definitions": _array(_ref("project_definition_row")),
            "references": _array(_ref("project_reference_row")),
            "instances": _array(_ref("project_instance_row")),
            "mappings": _array(_ref("project_binding_row")),
            "accesses": _array(_ref("project_access_row")),
            "nodes": _array(_ref("instantiation_node_row")),
            "unresolved": _array(_ref("instantiation_unresolved_row")),
            "graph": _ref("instantiation_graph"),
            "instantiation": _ref("instantiation_graph"),
            "ok": _boolean(),
            "counts": _ref("finding_counts"),
            "findings": _array(_ref("finding")),
        },
    )
    variants: list[JsonObject] = [
        _variant(
            ("schema", "mode", "programs", "edges", "diagnostics", "validation"),
            properties={"edges": _array(_ref("project_edge_row"))},
        ),
        _variant(
            ("schema", "mode", "edges", "validation"),
            properties={"edges": _array(_ref("project_edge_row"))},
        ),
        _variant(
            ("schema", "mode", "ok", "counts", "findings"),
        ),
    ]
    for kind, key, row_ref in (
        ("module-tree", "module_trees", "project_tree_node_row"),
        ("definitions", "definitions", "project_definition_row"),
        ("references", "references", "project_reference_row"),
        ("instances", "instances", "project_instance_row"),
        ("mappings", "mappings", "project_binding_row"),
        ("accesses", "accesses", "project_access_row"),
    ):
        variants.append(
            _variant(
                ("schema", "mode", "inspect", "rows", "validation", key),
                properties={
                    "inspect": _const(kind),
                    "rows": _array(_ref(row_ref)),
                    key: _array(_ref(row_ref)),
                },
            )
        )
    variants.append(
        _variant(
            (
                "schema",
                "mode",
                "inspect",
                "rows",
                "nodes",
                "edges",
                "unresolved",
                "graph",
                "instantiation",
                "validation",
            ),
            properties={
                "inspect": _const("instantiation"),
                "rows": _array(_ref("instantiation_node_row")),
                "nodes": _array(_ref("instantiation_node_row")),
                "edges": _array(_ref("instantiation_edge_row")),
            },
        )
    )
    return _document(
        schema_id,
        "sattline project payload",
        "Loaded project programs, dependency graph, inspection rows, instantiation graph, or findings.",
        properties=properties,
        defs=defs,
        required=("schema", "mode"),
        variants=variants,
    )


def _project_partial_schema() -> JsonObject:
    schema_id = SCHEMAS["project.partial"]
    defs = _project_defs()
    properties = _with_schema(
        schema_id,
        {
            "mode": _enum(_MODES),
            "status": _enum(("ok", "partial", "failed")),
            "targets": _array(_ref("project_partial_target")),
        },
    )
    return _document(
        schema_id,
        "sattline project --partial payload",
        "One independent load outcome per requested target.",
        properties=properties,
        defs=defs,
        required=("schema", "mode", "status", "targets"),
    )


def _facts_schema() -> JsonObject:
    schema_id = SCHEMAS["facts"]
    summary = _object(
        {
            "family": _enum(_FACT_FAMILIES),
            "total": _integer(minimum=0),
            "by_kind": _map_of(_integer(minimum=0)),
            "by_outcome": _map_of(_integer(minimum=0)),
        },
        required=("family", "total", "by_kind", "by_outcome"),
    )
    properties = _with_schema(
        schema_id,
        {
            "mode": _enum(_MODES),
            "family": _enum(_FACT_FAMILIES),
            "ok": _boolean(),
            "counts": _ref("finding_counts"),
            "findings": _array(_ref("finding")),
            "rows": _array(_ref("fact_row")),
            "count": _integer(minimum=0),
            "budget_exhausted": _boolean(),
            "limit": _nullable_integer(),
            "limit_truncated": _boolean(),
            "truncated": _boolean(),
            "filter_matched": _boolean(),
            "empty_reason": _nullable(_enum(("filter", "budget"))),
            "expansion_required": _boolean(),
            "summary": summary,
            "rows_omitted": _boolean(),
        },
    )
    variants = (
        _variant(
            (
                "schema",
                "mode",
                "family",
                "ok",
                "counts",
                "findings",
                "rows",
                "count",
                "budget_exhausted",
                "limit",
                "limit_truncated",
                "truncated",
                "filter_matched",
                "empty_reason",
                "expansion_required",
            )
        ),
        _variant(
            ("schema", "mode", "family", "ok", "counts", "findings", "rows", "count", "budget_exhausted"),
            properties={"ok": _const(False)},
        ),
    )
    return _document(
        schema_id,
        "sattline facts payload",
        "Rows from one policy-free project fact family, a summary projection, or a failure document.",
        properties=properties,
        required=("schema", "mode", "family"),
        variants=variants,
    )


def _contract_schema() -> JsonObject:
    schema_id = SCHEMAS["contract"]
    defs = _contract_defs()
    properties = _with_schema(
        schema_id,
        {
            "mode": _enum(_MODES),
            "ok": _boolean(),
            "counts": _ref("finding_counts"),
            "findings": _array(_ref("finding")),
            "subject_kind": _nullable(_enum(("definition", "instance"))),
            "subject_name": _string(),
            "unit": _string(),
            "program": _nullable_string(),
            "library": _nullable_string(),
            "source": _nullable_string(),
            "file": _nullable_string(),
            "module_path": _nullable(_array(_string())),
            "scope_path": _nullable(_array(_string())),
            "instance_path": _nullable(_array(_string())),
            "module_kind": _string(),
            "definition_key": _nullable_string(),
            "moduletype_name": _nullable_string(),
            "moduletype_owner": _nullable_string(),
            "span": _nullable(_ref("source_span")),
            "outcome": _ref("resolution_outcome"),
            "formals": _array(_ref("contract_formal")),
            "variables": _array(_ref("contract_variable")),
            "mappings": _array(_ref("contract_mapping")),
            "children": _array(_ref("contract_child")),
            "unresolved": _array(_ref("contract_unresolved")),
            "budget_exhausted": _boolean(),
            "unresolved_summary": _array(_ref("contract_unresolved_group")),
            "unresolved_total": _integer(minimum=0),
            "unresolved_truncated": _boolean(),
            "summary": _ref("contract_summary"),
        },
    )
    success_required = (
        "schema",
        "mode",
        "ok",
        "counts",
        "findings",
        "subject_kind",
        "subject_name",
        "unit",
        "program",
        "library",
        "source",
        "file",
        "module_path",
        "scope_path",
        "instance_path",
        "module_kind",
        "definition_key",
        "moduletype_name",
        "moduletype_owner",
        "span",
        "outcome",
        "formals",
        "variables",
        "mappings",
        "children",
        "unresolved",
        "budget_exhausted",
        "unresolved_summary",
        "unresolved_total",
        "unresolved_truncated",
        "summary",
    )
    failure_required = (
        "schema",
        "mode",
        "ok",
        "counts",
        "findings",
        "subject_kind",
        "unit",
        "program",
        "module_path",
        "scope_path",
        "instance_path",
        "formals",
        "variables",
        "mappings",
        "children",
        "unresolved",
        "budget_exhausted",
        "unresolved_summary",
        "unresolved_total",
        "unresolved_truncated",
        "summary",
    )
    variants = (
        _variant(success_required, properties={"ok": _const(True)}),
        _variant(failure_required, properties={"ok": _const(False)}),
    )
    return _document(
        schema_id,
        "sattline contract payload",
        "The policy-free contract of one module definition or concrete module instance.",
        properties=properties,
        defs=defs,
        required=("schema", "mode", "ok", "counts", "findings"),
        variants=variants,
    )


def _graphics_schema() -> JsonObject:
    schema_id = SCHEMAS["graphics"]
    binding = _object(
        {
            "kind": _enum(("var", "lit", "expr")),
            "text": _string(),
            "line": _nullable_integer(),
            "column": _nullable_integer(),
        },
        required=("kind", "text", "line", "column"),
    )
    message = _object(
        {
            "severity": _enum(("error", "warning")),
            "message": _string(),
            "line": _integer(),
            "column": _integer(),
        },
        required=("severity", "message", "line", "column"),
    )
    properties = _with_schema(
        schema_id,
        {
            "file": _string(),
            "bindings": _array(binding),
            "messages": _array(message),
            "ok": _boolean(),
            "counts": _ref("finding_counts"),
            "findings": _array(_ref("finding")),
        },
    )
    return _document(
        schema_id,
        "sattline graphics payload",
        "Bindings and scan messages from one graphics companion.",
        properties=properties,
        required=("schema", "file", "bindings", "messages", "ok", "counts", "findings"),
    )


def _decode_schema() -> JsonObject:
    schema_id = SCHEMAS["decode"]
    properties = _with_schema(
        schema_id,
        {
            "file": _string(),
            "encoding": _enum(_ENCODINGS),
            "original_length": _integer(minimum=0),
            "decoded_length": _integer(minimum=0),
            "decoded": _string(),
        },
    )
    return _document(
        schema_id,
        "sattline decode payload",
        "The decode report, optionally carrying the decoded text.",
        properties=properties,
        required=("schema", "file", "encoding", "original_length", "decoded_length"),
    )


def _diff_schema() -> JsonObject:
    schema_id = SCHEMAS["diff"]
    delta = _object(
        {
            "rule": _string(),
            "message": _string(),
            "count": _integer(minimum=0),
        },
        required=("rule", "message", "count"),
    )
    semantic_change = _object(
        {
            "path": _array(_string()),
            "display_path": _string(),
            "kind": _enum(("root", "module", "frame", "moduletype", "record", "instance")),
            "change": _enum(("added", "removed", "changed", "unchanged")),
            "old_fingerprint": _nullable_string(),
            "new_fingerprint": _nullable_string(),
        },
        required=("path", "display_path", "kind", "change", "old_fingerprint", "new_fingerprint"),
    )
    semantic = _object(
        {
            "changed": _boolean(),
            "entries": _array(semantic_change),
            "added": _array(semantic_change),
            "removed": _array(semantic_change),
            "changed_entries": _array(semantic_change),
            "unchanged": _array(semantic_change),
        },
        required=("changed", "entries", "added", "removed", "changed_entries", "unchanged"),
    )
    side = _object(
        {
            "file": _string(),
            "parsed": _boolean(),
        },
        required=("file", "parsed"),
    )
    findings = _object(
        {
            "added": _array(delta),
            "removed": _array(delta),
        },
        required=("added", "removed"),
    )
    counts = _object(
        {
            "changed": _map_of(
                _object(
                    {
                        "old": _nullable_integer(),
                        "new": _nullable_integer(),
                    },
                    required=("old", "new"),
                )
            )
        },
        required=("changed",),
    )
    properties = _with_schema(
        schema_id,
        {
            "old": side,
            "new": side,
            "findings": findings,
            "counts": counts,
            "semantic": _nullable(semantic),
        },
    )
    return _document(
        schema_id,
        "sattline diff payload",
        "Finding deltas, changed structural counts, and optional semantic module differences between two units.",
        properties=properties,
        required=("schema", "old", "new", "findings", "counts"),
    )


def _corpus_schema() -> JsonObject:
    schema_id = SCHEMAS["corpus"]
    row = _object(
        {
            "file": _string(),
            "errors": _integer(minimum=0),
            "rules": _map_of(_integer(minimum=0)),
            "detail": _nullable_string(),
        },
        required=("file", "errors", "rules", "detail"),
    )
    properties = _with_schema(
        schema_id,
        {
            "files": _integer(minimum=0),
            "clean": _integer(minimum=0),
            "failing": _integer(minimum=0),
            "rules": _map_of(_integer(minimum=0)),
            "results": _array(row),
        },
    )
    return _document(
        schema_id,
        "sattline corpus payload",
        "Batch parse and validation summary for a source tree, with per-file rows unless --summary is given.",
        properties=properties,
        required=("schema", "files", "clean", "failing", "rules", "results"),
    )


def _rules_schema() -> JsonObject:
    schema_id = SCHEMAS["rules"]
    rule = _object(
        {
            "id": _string(),
            "name": _string(),
            "scope": _enum(_RULE_SCOPES),
            "status": _enum(_RULE_STATUSES),
            "retired": _boolean(),
            "summary": _string(),
            "details": _nullable_string(),
        },
        required=("id", "name", "scope", "status", "retired", "summary", "details"),
    )
    synthetic = _object(
        {
            "id": _string(),
            "summary": _string(),
        },
        required=("id", "summary"),
    )
    properties = _with_schema(
        schema_id,
        {
            "count": _integer(minimum=0),
            "rules": _array(rule),
            "synthetic": _array(synthetic),
            "summary": _const(True),
        },
    )
    variants = (
        _variant(("schema", "count", "rules", "synthetic")),
        _variant(
            ("schema", "summary", "count"),
            properties={"summary": _const(True)},
        ),
    )
    return _document(
        schema_id,
        "sattline rules payload",
        "The validator rule registry listing, or a JSONL summary object.",
        properties=properties,
        variants=variants,
    )


_BUILDERS: Mapping[str, Callable[[], JsonObject]] = {
    "version": _version_schema,
    "check": _check_schema,
    "parse": _parse_schema,
    "query": _query_schema,
    "search": _search_schema,
    "review": _review_schema,
    "project": _project_schema,
    "project.partial": _project_partial_schema,
    "facts": _facts_schema,
    "contract": _contract_schema,
    "graphics": _graphics_schema,
    "decode": _decode_schema,
    "diff": _diff_schema,
    "corpus": _corpus_schema,
    "rules": _rules_schema,
}


#: Every schema id mapped to its exported JSON Schema document.
SCHEMA_REGISTRY: dict[str, JsonObject] = {
    SCHEMAS[name]: builder() for name, builder in _BUILDERS.items() if callable(builder)
}


def schema_ids() -> tuple[str, ...]:
    """Return the schema ids in authoritative order."""
    return SCHEMA_IDS


def schema_document(schema_id: str) -> JsonObject:
    """Return the schema document for *schema_id*.

    Both the full id (``sattline.v1.check``) and the short command name
    (``check``) are accepted.  A fresh mapping copy is returned so callers
    cannot mutate the registry.
    """
    resolved = schema_id if schema_id in SCHEMA_REGISTRY else SCHEMAS.get(schema_id)
    if resolved is None:
        known = ", ".join(SCHEMA_REGISTRY)
        raise KeyError(f"unknown schema id {schema_id!r}; expected one of: {known}")
    document = SCHEMA_REGISTRY[resolved]
    return _copy_json_object(document)


def _copy_json_object(value: JsonObject) -> JsonObject:
    copied: JsonObject = {}
    for key, item in value.items():
        copied[key] = _copy_json_value(item)
    return copied


def _copy_json_value(value: JsonValue) -> JsonValue:
    if isinstance(value, dict):
        return _copy_json_object(value)
    if isinstance(value, list):
        items: list[JsonValue] = []
        for item in value:
            items.append(_copy_json_value(item))
        return items
    return value
