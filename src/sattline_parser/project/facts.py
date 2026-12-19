"""Policy-free fact queries over a resolved project snapshot.

This module projects the existing resolved project facts into one flat,
selectable row model for consumers and the CLI. It owns no second resolver,
does not walk the AST, and does not recompute storage, semantic, journal,
event, call, or binding facts: every family is read from :class:`ProjectIndex`
and its existing projections.

Each row carries the owning unit, program, library, source key, file, span,
line, and column where the fact has one, plus the family-specific fields and a
shared :class:`~sattline_parser.outcomes.ResolutionOutcome` where a resolution
status applies. No row carries severity, a rule id, a finding, or any other
policy verdict.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TypeGuard

from sattline_parser._json_data import to_jsonable
from sattline_parser._json_types import JsonShapeError, require_json_object
from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.models.freeze import FrozenMapping
from sattline_parser.names import fold_identifier
from sattline_parser.outcomes import OutcomeKind, OutcomeReason, ResolutionOutcome

from .index import ProjectIndex
from .introspection import CallArgumentFact, ResolvedCall, ResolvedDefinition
from .module_selectors import (
    ModuleSelector,
    classify_module_selector,
    instance_moduletype_names,
    known_selector_paths,
    module_selector_matches_paths,
    parse_module_selector,
)
from .outcome_adapters import (
    adapt_event_failure_fact,
    adapt_event_failure_kind,
    adapt_event_trigger_fact,
    adapt_event_value_constraint_fact,
    adapt_expanded_module_instance,
    adapt_journal_dictionary_tag_reason,
    adapt_journal_layout_compatibility,
    adapt_journal_tag_index_state,
    adapt_resolved_call,
    adapt_resolved_parameter_binding,
    adapt_storage_location,
    adapt_storage_unresolved_fact,
)
from .ownership import program_ownership
from .project import SattLineProject
from .semantic_facts import (
    EventConditionNameFact,
    EventDefinitionFact,
    EventFailureFact,
    EventFailureKind,
    EventObjectCallFact,
    EventPendingTimeFilterStatusFact,
    EventQueueOutputLayoutFact,
    EventRegistrationFact,
    EventTimeFilterStatusEffectFact,
    EventTriggerFact,
    EventValueConstraintFact,
    InteractorEventPropertiesFact,
    JournalActionFact,
    JournalCallLayoutFact,
    JournalChannelEffectFact,
    JournalEffectFact,
    JournalFilteredReadFact,
    JournalLayoutComparisonFact,
    JournalTagFact,
    JournalTagIndexFact,
    SemanticFacts,
)
from .storage import (
    ResolvedParameterBinding,
    StorageBudget,
    StorageExpansion,
    StorageUnresolvedReason,
)

__all__ = [
    "FACT_FAMILIES",
    "FactFamily",
    "FactQueryError",
    "FactQueryResult",
    "FactRow",
    "query_facts",
]

#: Every supported fact family in CLI help order.
FACT_FAMILIES: tuple[str, ...] = (
    "storage-inventory",
    "semantic-facts",
    "journal-facts",
    "event-facts",
    "call-arguments",
    "parameter-bindings",
)

_PATH_SEGMENT_RE = re.compile(r"\s*((?:TypeDef:)?'[^'\r\n]+'(?:#\d+)?|[^./\\]+)", re.IGNORECASE)
_UNRESOLVED_KINDS = frozenset({OutcomeKind.UNRESOLVED, OutcomeKind.AMBIGUOUS, OutcomeKind.UNPROVEN})
_COMMON_FIELD_KEYS = frozenset({"owner", "program", "library", "source", "file", "span", "line", "column"})
_COMMON_ROW_KEYS = frozenset(
    {"family", "kind", "owner", "program", "library", "source", "file", "span", "line", "column", "outcome"}
)


class FactFamily(StrEnum):
    """One supported project fact family."""

    STORAGE_INVENTORY = "storage-inventory"
    SEMANTIC_FACTS = "semantic-facts"
    JOURNAL_FACTS = "journal-facts"
    EVENT_FACTS = "event-facts"
    CALL_ARGUMENTS = "call-arguments"
    PARAMETER_BINDINGS = "parameter-bindings"


class FactQueryError(ValueError):
    """A fact query named an unknown family, unit, instance, or formal."""


def _empty_fields() -> Mapping[str, object]:
    return FrozenMapping[str, object]()


@dataclass(frozen=True, slots=True)
class FactRow:
    """One projected project fact with common ownership and source fields.

    ``fields`` carries the family-specific JSON-friendly values. ``outcome`` is
    the shared policy-free resolution outcome when the fact has a resolution
    status.
    """

    family: FactFamily
    kind: str
    owner: str | None = None
    program: str | None = None
    library: str | None = None
    source: str | None = None
    file: str | None = None
    span: SourceSpan | None = None
    line: int | None = None
    column: int | None = None
    fields: Mapping[str, object] = field(default_factory=_empty_fields)
    outcome: ResolutionOutcome | None = None
    match_names: tuple[str, ...] = ()

    def to_json(self, *, fields: Sequence[str] | None = None) -> dict[str, object]:
        """Return a JSON-ready mapping with common fields and optional projection."""
        payload: dict[str, object] = {
            "family": self.family.value,
            "kind": self.kind,
        }
        payload.update(_json_mapping(self.fields))
        payload["owner"] = self.owner
        payload["program"] = self.program
        payload["library"] = self.library
        payload["source"] = self.source
        payload["file"] = self.file
        payload["span"] = to_jsonable(self.span)
        payload["line"] = self.line
        payload["column"] = self.column
        payload["outcome"] = None if self.outcome is None else to_jsonable(self.outcome)
        if fields is not None:
            selected = set(fields)
            payload = {key: value for key, value in payload.items() if key in _COMMON_ROW_KEYS or key in selected}
        return payload

    def to_text(self, *, fields: Sequence[str] | None = None) -> str:
        """Return a compact human-readable line for text output."""
        payload = self.to_json(fields=fields)
        location = _location_text(self.source, self.line, self.column)
        parts = [self.family.value, self.kind, location]
        if self.program is not None:
            parts.append(f"program={self.program}")
        common_keys = {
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
            "call",
        }
        for key, value in payload.items():
            if key in common_keys:
                continue
            rendered = _text_value(key, value)
            if rendered is not None:
                parts.append(f"{key}={rendered}")
        outcome = _str_mapping(payload.get("outcome"))
        if outcome is not None:
            parts.append(f"outcome={outcome.get('kind')}/{outcome.get('reason')}")
        return " ".join(part for part in parts if part)


@dataclass(frozen=True, slots=True)
class FactQueryResult:
    """The ordered rows of one fact query and its projection state."""

    family: FactFamily
    rows: tuple[FactRow, ...]
    budget_exhausted: bool = False
    limit: int | None = None
    limit_truncated: bool = False
    expansion_required: bool = True

    @property
    def count(self) -> int:
        """Number of rows in this result."""
        return len(self.rows)

    @property
    def filter_matched(self) -> bool:
        """Whether any row matched the selectors and filters."""
        return bool(self.rows)

    @property
    def truncated(self) -> bool:
        """Whether a row limit or an expansion budget truncated the result."""
        return self.limit_truncated or self.budget_exhausted

    @property
    def empty_reason(self) -> str | None:
        """Why an empty result is empty, or ``None`` when it has rows."""
        if self.rows:
            return None
        return "budget" if self.budget_exhausted else "filter"

    def metadata_fields(self) -> dict[str, object]:
        """Additive result fields that report truncation and expansion state."""
        return {
            "limit": self.limit,
            "limit_truncated": self.limit_truncated,
            "truncated": self.truncated,
            "filter_matched": self.filter_matched,
            "empty_reason": self.empty_reason,
            "expansion_required": self.expansion_required,
        }

    def kind_counts(self) -> dict[str, int]:
        """Return row counts by family row kind."""
        counts: Counter[str] = Counter(row.kind for row in self.rows)
        return dict(sorted(counts.items()))

    def outcome_counts(self) -> dict[str, int]:
        """Return row counts by shared outcome kind, or ``none`` when absent."""
        counts: Counter[str] = Counter("none" if row.outcome is None else row.outcome.kind.value for row in self.rows)
        return dict(sorted(counts.items()))

    def summary(self) -> dict[str, object]:
        """Return compact counts by family, row kind, and outcome kind."""
        return {
            "family": self.family.value,
            "total": self.count,
            "by_kind": self.kind_counts(),
            "by_outcome": self.outcome_counts(),
        }

    def __iter__(self) -> Iterator[FactRow]:
        return iter(self.rows)

    def __len__(self) -> int:
        return len(self.rows)

    def to_json(self) -> dict[str, object]:
        """Return a small JSON-ready result summary."""
        return {
            "family": self.family.value,
            "rows": [row.to_json() for row in self.rows],
            "count": self.count,
            "budget_exhausted": self.budget_exhausted,
            **self.metadata_fields(),
        }


@dataclass(frozen=True, slots=True)
class _Common:
    owner: str | None = None
    program: str | None = None
    library: str | None = None
    source: str | None = None
    file: str | None = None
    span: SourceSpan | None = None
    line: int | None = None
    column: int | None = None


@dataclass(frozen=True, slots=True)
class _UnitRecord:
    owner: str
    program: str
    file: str | None
    library: str | None
    source: str | None


def _parse_family(value: FactFamily | str) -> FactFamily:
    try:
        return value if isinstance(value, FactFamily) else FactFamily(value)
    except ValueError:
        raise FactQueryError(f"unknown fact family: {value!r}") from None


def _parse_path_selector(value: str | Sequence[str] | None, *, label: str) -> tuple[str, ...] | None:
    if value is None:
        return None
    if isinstance(value, str):
        parts = tuple(part.strip() for part in _PATH_SEGMENT_RE.findall(value) if part.strip())
    else:
        parts = tuple(part for part in value if part)
    if not parts:
        raise FactQueryError(f"{label} selector requires a path")
    return parts


def _display_selector(value: str | Sequence[str] | None) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return ".".join(value)


def _folded_path(path: Sequence[str]) -> tuple[str, ...]:
    return tuple(fold_identifier(segment) for segment in path)


def _path_has_prefix(path: Sequence[str], wanted: Sequence[str]) -> bool:
    if len(path) < len(wanted):
        return False
    return tuple(fold_identifier(segment) for segment in path[: len(wanted)]) == tuple(wanted)


def _span_coords(span: SourceSpan | None) -> tuple[SourceSpan | None, int | None, int | None]:
    if span is None:
        return None, None, None
    return span, span.line, span.column


def _call_common(call: ResolvedCall) -> _Common:
    span, line, column = _span_coords(call.span)
    if line is None:
        line = call.line if call.line > 0 else None
    if column is None:
        column = call.column if call.column > 0 else None
    return _Common(
        owner=call.owner,
        program=call.program,
        library=call.library,
        source=call.source,
        file=call.file,
        span=span,
        line=line,
        column=column,
    )


def _row_line_column(common: _Common) -> tuple[int | None, int | None, SourceSpan | None]:
    span = common.span
    if span is not None:
        return span.line, span.column, span
    return common.line, common.column, None


def _make_row(
    family: FactFamily,
    kind: str,
    common: _Common,
    fields: Mapping[str, object],
    *,
    outcome: ResolutionOutcome | None = None,
    match_names: tuple[str, ...] = (),
) -> FactRow:
    prepared = _prepare_fields(fields)
    for key in _COMMON_FIELD_KEYS:
        prepared.pop(key, None)
    line, column, span = _row_line_column(common)
    return FactRow(
        family=family,
        kind=kind,
        owner=common.owner,
        program=common.program,
        library=common.library,
        source=common.source,
        file=common.file,
        span=span,
        line=line,
        column=column,
        fields=FrozenMapping(prepared),
        outcome=outcome,
        match_names=match_names,
    )


def _is_object_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, Mapping)


def _is_object_sequence(value: object) -> TypeGuard[Sequence[object]]:
    return isinstance(value, (list, tuple))


def _json_mapping(value: object) -> dict[str, object]:
    converted = to_jsonable(value)
    try:
        return dict(require_json_object(converted).items())
    except JsonShapeError:
        return {}


def _str_mapping(value: object) -> Mapping[str, object] | None:
    if not _is_object_mapping(value):
        return None
    mapping: dict[str, object] = {}
    for key, item in value.items():
        if isinstance(key, str):
            mapping[key] = item
    return mapping


def _prepare_fields(fields: Mapping[str, object]) -> dict[str, object]:
    return _json_mapping(fields)


def _storage_json(storage: object) -> dict[str, object] | None:
    if storage is None:
        return None
    return _json_mapping(storage)


def _fact_fields(fact: object, *, renames: Mapping[str, str] | None = None) -> dict[str, object]:
    data = _json_mapping(fact)
    if renames:
        for old, new in renames.items():
            data[new] = data.pop(old)
    return data


def _unit_catalog(index: ProjectIndex) -> tuple[_UnitRecord, ...]:
    catalog: list[_UnitRecord] = []
    for unit_key, program in index.programs_by_unit().items():
        file, library, source = program_ownership(program)
        catalog.append(
            _UnitRecord(
                owner=unit_key,
                program=program.name,
                file=file,
                library=library,
                source=source,
            )
        )
    return tuple(catalog)


def _resolve_unit(
    project: SattLineProject | None,
    catalog: Sequence[_UnitRecord],
    selector: str,
) -> _UnitRecord:
    if project is not None:
        try:
            program = project.get(selector)
        except KeyError:
            raise FactQueryError(f"program {selector!r} is not in the loaded graph") from None
        for record in catalog:
            if record.program == program.name:
                return record
        raise FactQueryError(f"program {selector!r} is not in the loaded graph")
    folded = fold_identifier(selector)
    for record in catalog:
        if selector == record.owner or folded in {
            fold_identifier(record.owner),
            fold_identifier(record.program),
        }:
            return record
    raise FactQueryError(f"program {selector!r} is not in the loaded graph")


def _catalog_for_owner(catalog: Sequence[_UnitRecord], owner: str) -> _UnitRecord | None:
    for record in catalog:
        if record.owner == owner:
            return record
    return None


def _catalog_for_program(catalog: Sequence[_UnitRecord], program: str | None) -> _UnitRecord | None:
    if program is None:
        return None
    folded = fold_identifier(program)
    for record in catalog:
        if fold_identifier(record.program) == folded:
            return record
    return None


def _known_instance_paths(expansion: StorageExpansion) -> tuple[tuple[str, ...], ...]:
    return tuple(instance.path for instance in expansion.inventory.instances)


def _validate_instance(
    expansion: StorageExpansion,
    parsed: tuple[str, ...] | None,
    display: str,
) -> tuple[str, ...] | None:
    if parsed is None:
        return None
    folded = _folded_path(parsed)
    known = _known_instance_paths(expansion)
    if not any(_path_has_prefix(path, folded) for path in known):
        raise FactQueryError(f"instance {display!r} is not in the loaded project")
    return parsed


def _validate_formal(expansion: StorageExpansion, formal: str | None) -> str | None:
    if formal is None:
        return None
    wanted = fold_identifier(formal)
    if not any(
        fold_identifier(binding.formal_name) == wanted
        for instance in expansion.inventory.instances
        for binding in instance.parameter_bindings
    ):
        raise FactQueryError(f"formal {formal!r} is not bound in the loaded project")
    return wanted


def _semantic_facts(
    index: ProjectIndex,
    unit_key: str | None,
    budget: StorageBudget | None,
) -> SemanticFacts:
    if unit_key is None:
        if budget is None:
            return index.semantic_facts
        return index.semantic_facts_for(None, budget=budget)
    return index.semantic_facts_for(unit_key, budget=budget)


def _storage_expansion(
    index: ProjectIndex,
    unit_key: str | None,
    budget: StorageBudget | None,
) -> StorageExpansion:
    return index.storage_expansion(unit_key, budget=budget)


_CALL_FACT_TYPES = (
    JournalCallLayoutFact,
    JournalTagFact,
    JournalTagIndexFact,
    JournalFilteredReadFact,
    JournalChannelEffectFact,
    JournalActionFact,
    JournalEffectFact,
    EventRegistrationFact,
    EventDefinitionFact,
    EventFailureFact,
    EventValueConstraintFact,
    EventTriggerFact,
    EventObjectCallFact,
    EventTimeFilterStatusEffectFact,
)


def _primary_call(fact: object) -> ResolvedCall | None:
    if isinstance(fact, JournalLayoutComparisonFact):
        return fact.write_call
    if isinstance(fact, (EventConditionNameFact, EventQueueOutputLayoutFact)):
        return fact.call
    if isinstance(fact, _CALL_FACT_TYPES):
        return fact.call
    return None


def _fact_common(fact: object) -> _Common:
    call = _primary_call(fact)
    if call is not None:
        return _call_common(call)
    if isinstance(fact, InteractorEventPropertiesFact):
        span, line, column = _span_coords(fact.span)
        return _Common(
            owner=fact.owner,
            program=fact.program,
            library=fact.library,
            source=fact.source,
            file=fact.file,
            span=span,
            line=line,
            column=column,
        )
    return _Common()


def _call_row_common(call: ResolvedCall) -> _Common:
    return _call_common(call)


def _call_outcome(call: ResolvedCall) -> ResolutionOutcome:
    return adapt_resolved_call(call)


def _storage_rows(
    index: ProjectIndex,
    expansion: StorageExpansion,
    catalog: Sequence[_UnitRecord],
) -> Iterator[FactRow]:
    family = FactFamily.STORAGE_INVENTORY
    definitions_by_unit: dict[str, dict[str, ResolvedDefinition]] = {}
    moduletype_names = instance_moduletype_names(
        (instance.path, instance.moduletype_name) for instance in expansion.inventory.instances
    )
    for instance in expansion.inventory.instances:
        record = _catalog_for_owner(catalog, instance.unit)
        common = _Common(
            owner=instance.unit,
            program=instance.program,
            library=record.library if record is not None else instance.library,
            source=record.source if record is not None else instance.source,
            file=record.file if record is not None else instance.file,
            span=instance.span,
        )
        fields = _fact_fields(instance, renames={"kind": "instance_kind"})
        fields.pop("status", None)
        fields.pop("unresolved_reason", None)
        fields["display_path"] = instance.display_path
        fields.setdefault("name", instance.name)
        yield _make_row(
            family,
            "instances",
            common,
            fields,
            outcome=adapt_expanded_module_instance(instance),
            match_names=moduletype_names.get(instance.path, ()),
        )
    for location in expansion.inventory.locations:
        record = _catalog_for_owner(catalog, location.unit)
        definition: ResolvedDefinition | None = None
        if location.definition_key is not None:
            unit_definitions = definitions_by_unit.get(location.unit)
            if unit_definitions is None:
                unit_definitions = {
                    definition_item.key: definition_item for definition_item in index.definitions_for(location.unit)
                }
                definitions_by_unit[location.unit] = unit_definitions
            definition = unit_definitions.get(location.definition_key)
        span = definition.span if definition is not None else None
        common = _Common(
            owner=location.unit,
            program=location.program,
            library=location.library,
            source=record.source if record is not None else (definition.source if definition is not None else None),
            file=record.file if record is not None else (definition.file if definition is not None else None),
            span=span,
        )
        fields = {
            "name": location.qualified_path[-1] if location.qualified_path else None,
            "unit": location.unit,
            "path": list(location.qualified_path),
            "qualified_path": list(location.qualified_path),
            "display_path": location.display_path,
            "module_path": list(location.module_path),
            "variable_path": list(location.variable_path),
            "field_path": list(location.field_path),
            "datatype": location.datatype,
            "modifiers": list(location.modifiers),
            "const": location.const,
            "state": location.state,
            "opsave": location.opsave,
            "definition_key": location.definition_key,
            "alias_paths": [list(path) for path in location.alias_paths],
            "aliases": [".".join(path) for path in location.alias_paths],
            "all_paths": [list(path) for path in location.all_paths],
            "storage": _storage_json(location.storage),
        }
        yield _make_row(
            family,
            "locations",
            common,
            fields,
            outcome=adapt_storage_location(location),
        )
    for fact in expansion.inventory.unresolved:
        record = _catalog_for_owner(catalog, fact.unit)
        common = _Common(
            owner=fact.unit,
            program=fact.program,
            library=record.library if record is not None else None,
            source=record.source if record is not None else None,
            file=record.file if record is not None else None,
            span=fact.span,
        )
        fields = {
            "name": fact.path[-1] if fact.path else None,
            "unit": fact.unit,
            "path": list(fact.path),
            "display_path": fact.display_path,
            "gap_kind": fact.kind,
            "detail": fact.detail,
            "budget_limit": fact.reason is StorageUnresolvedReason.EXPANSION_LIMIT,
        }
        yield _make_row(
            family,
            "unresolved",
            common,
            fields,
            outcome=adapt_storage_unresolved_fact(fact),
        )


def _semantic_fact_rows(facts: SemanticFacts) -> Iterator[FactRow]:
    family = FactFamily.SEMANTIC_FACTS
    for relationship in facts.relationships:
        call = relationship.call
        fields = {
            "name": call.name,
            "call_name": call.name,
            "domain": relationship.domain,
            "relationship_kind": relationship.kind.value,
            "operation": relationship.operation,
            "subject": relationship.subject,
            "argument_position": relationship.argument_position,
            "target_key": relationship.target_key,
            "target": call.target,
            "call_kind": call.call_kind.value,
            "module_path": list(call.module_path),
            "instance_path": list(call.instance_path),
            "instance_display_path": call.instance_display_path,
            "storage": _storage_json(relationship.storage),
            "field_offset": list(relationship.field_offset.folded_segments),
            "related_keys": list(relationship.related_keys),
            "detail": relationship.detail,
            "call": _json_mapping(call),
        }
        yield _make_row(
            family,
            "relationships",
            _call_common(call),
            fields,
            outcome=_call_outcome(call),
        )


def _journal_outcome(
    group: str,
    fact: object,
) -> ResolutionOutcome | None:
    if isinstance(
        fact,
        (JournalCallLayoutFact, JournalTagFact, JournalFilteredReadFact, JournalChannelEffectFact, JournalEffectFact),
    ):
        return adapt_resolved_call(fact.call)
    if isinstance(fact, JournalLayoutComparisonFact):
        return adapt_journal_layout_compatibility(fact.compatibility)
    if isinstance(fact, JournalTagIndexFact):
        return adapt_journal_tag_index_state(fact.state)
    if isinstance(fact, JournalActionFact):
        if fact.rejection_reason is not None:
            return adapt_journal_dictionary_tag_reason(fact.rejection_reason)
        return adapt_resolved_call(fact.call)
    del group
    return None


def _event_outcome(group: str, fact: object) -> ResolutionOutcome | None:
    if isinstance(fact, EventConditionNameFact):
        return adapt_resolved_call(fact.call) if fact.call is not None else None
    if isinstance(fact, EventRegistrationFact):
        if fact.duplicate:
            return adapt_event_failure_kind(EventFailureKind.DUPLICATE_REGISTERED_NAME)
        return adapt_resolved_call(fact.call)
    if isinstance(fact, EventDefinitionFact):
        return adapt_resolved_call(fact.call)
    if isinstance(fact, EventValueConstraintFact):
        return adapt_event_value_constraint_fact(fact)
    if isinstance(fact, EventTriggerFact):
        return adapt_event_trigger_fact(fact)
    if isinstance(fact, EventQueueOutputLayoutFact):
        return adapt_resolved_call(fact.call) if fact.call is not None else None
    if isinstance(fact, EventTimeFilterStatusEffectFact):
        return adapt_resolved_call(fact.call)
    if isinstance(fact, EventFailureFact):
        return adapt_event_failure_fact(fact)
    if isinstance(fact, EventObjectCallFact):
        if fact.definition_call is not None:
            return adapt_resolved_call(fact.call)
        return ResolutionOutcome(
            kind=OutcomeKind.UNRESOLVED,
            reason=OutcomeReason.NO_SELECTED_OWNER,
            target=fact.definition_name,
            owner=fact.call.owner,
            unit=fact.call.program,
            library=fact.call.library,
            path=fact.call.module_path,
            span=fact.call.span,
            scope=fact.call.source,
            detail=fact.operation.value,
        )
    del group
    return None


def _fact_rows_for_group(
    family: FactFamily,
    group: str,
    facts: Sequence[object],
    *,
    renames: Mapping[str, str] | None = None,
    outcome_fn: Callable[[str, object], ResolutionOutcome | None],
) -> Iterator[FactRow]:
    for fact in facts:
        call = _primary_call(fact)
        fields = _fact_fields(fact, renames=renames)
        if call is not None:
            fields.setdefault("name", call.name)
            fields.setdefault("call_name", call.name)
            fields.setdefault("module_path", list(call.module_path))
            fields.setdefault("instance_path", list(call.instance_path))
            fields.setdefault("target", call.target)
            fields.setdefault("call_kind", call.call_kind.value)
        else:
            for key in ("function_name", "interact_type", "record_name"):
                value = fields.get(key)
                if isinstance(value, str):
                    fields["name"] = value
                    break
        if isinstance(fact, EventPendingTimeFilterStatusFact):
            fields.setdefault("name", None)
        outcome = outcome_fn(group, fact)
        yield _make_row(
            family,
            group,
            _fact_common(fact),
            fields,
            outcome=outcome,
        )


def _journal_rows(facts: SemanticFacts) -> Iterator[FactRow]:
    journal = facts.journal
    family = FactFamily.JOURNAL_FACTS
    groups: tuple[tuple[str, Sequence[object], Mapping[str, str]], ...] = (
        ("layouts", journal.layouts, {}),
        ("layout_comparisons", journal.layout_comparisons, {}),
        ("tags", journal.tags, {}),
        ("tag_indices", journal.tag_indices, {}),
        ("filtered_reads", journal.filtered_reads, {}),
        ("channel_effects", journal.channel_effects, {}),
        ("actions", journal.actions, {}),
        ("effects", journal.effects, {"kind": "effect_kind"}),
    )
    for group, items, renames in groups:
        yield from _fact_rows_for_group(
            family,
            group,
            items,
            renames=renames,
            outcome_fn=_journal_outcome,
        )


def _event_rows(facts: SemanticFacts) -> Iterator[FactRow]:
    event = facts.event
    family = FactFamily.EVENT_FACTS
    groups: tuple[tuple[str, Sequence[object], Mapping[str, str]], ...] = (
        ("names", event.names, {}),
        ("registrations", event.registrations, {}),
        ("definitions", event.definitions, {}),
        ("constraints", event.constraints, {"kind": "constraint_kind", "outcome": "constraint_outcome"}),
        ("triggers", event.triggers, {}),
        ("object_calls", event.object_calls, {}),
        ("failures", event.failures, {"kind": "failure_kind"}),
        ("pending_time_filter_status", (event.pending_time_filter_status,), {}),
        ("time_filter_status_effects", event.time_filter_status_effects, {}),
        ("interactor_properties", event.interactor_properties, {}),
        ("queue_layout", (event.queue_layout,), {}),
        ("queue_outputs", event.queue_outputs, {}),
    )
    for group, items, renames in groups:
        yield from _fact_rows_for_group(
            family,
            group,
            items,
            renames=renames,
            outcome_fn=_event_outcome,
        )


def _argument_fact_json(argument: CallArgumentFact) -> dict[str, object]:
    data = _json_mapping(argument)
    span = argument.span
    if span is not None:
        data["line"] = span.line
        data["column"] = span.column
    else:
        data["line"] = None
        data["column"] = None
    return data


def _call_fields(call: ResolvedCall) -> dict[str, object]:
    return {
        "name": call.name,
        "call_name": call.name,
        "target": call.target,
        "signature": None if call.signature is None else _json_mapping(call.signature),
        "call_kind": call.call_kind.value,
        "module_path": list(call.module_path),
        "module_context": call.module_context,
        "instance_path": list(call.instance_path),
        "instance_display_path": call.instance_display_path,
        "length": call.length,
        "origin": call.origin.value,
        "argument_facts": [_argument_fact_json(argument) for argument in call.argument_facts],
    }


def _call_argument_rows(
    index: ProjectIndex,
    facts: SemanticFacts,
    unit_key: str | None,
) -> Iterator[FactRow]:
    family = FactFamily.CALL_ARGUMENTS
    calls: Sequence[ResolvedCall] = index.calls if unit_key is None else index.calls_for(unit_key)
    for call in calls:
        yield _make_row(
            family,
            "calls",
            _call_row_common(call),
            _call_fields(call),
            outcome=_call_outcome(call),
        )
    for call in facts.instance_calls:
        yield _make_row(
            family,
            "instance_calls",
            _call_row_common(call),
            _call_fields(call),
            outcome=_call_outcome(call),
        )


def _storage_identity_fields(binding: ResolvedParameterBinding) -> dict[str, object] | None:
    return None if binding.source_storage is None else _storage_json(binding.source_storage)


def _binding_rows(
    expansion: StorageExpansion,
    catalog: Sequence[_UnitRecord],
    moduletype_names: Mapping[tuple[str, ...], tuple[str, ...]],
) -> Iterator[FactRow]:
    family = FactFamily.PARAMETER_BINDINGS
    for instance in expansion.inventory.instances:
        module_names = moduletype_names.get(instance.path, ())
        for binding in instance.parameter_bindings:
            program = binding.instance_path[0] if binding.instance_path else None
            record = _catalog_for_program(catalog, program)
            common = _Common(
                owner=record.owner if record is not None else None,
                program=program,
                library=record.library if record is not None else None,
                source=record.source if record is not None else None,
                file=record.file if record is not None else None,
                span=None,
            )
            fields = {
                "name": binding.formal_name,
                "call_name": binding.formal_name,
                "instance_path": list(binding.instance_path),
                "display_path": ".".join(binding.instance_path),
                "moduletype_name": instance.moduletype_name,
                "moduletype_owner": instance.moduletype_owner,
                "formal_name": binding.formal_name,
                "formal_datatype": binding.formal_datatype,
                "position": binding.position,
                "source_kind": binding.source_kind.value,
                "source_text": binding.source_text,
                "source_storage": _storage_identity_fields(binding),
                "source_datatype": binding.source_datatype,
                "literal_value": to_jsonable(binding.literal_value),
                "alias_depth": binding.alias_depth,
            }
            outcome = adapt_resolved_parameter_binding(
                binding,
                owner=common.owner,
                library=common.library,
                path=binding.instance_path,
                span=common.span,
                scope="parameter-binding",
            )
            yield _make_row(
                family,
                "bindings",
                common,
                fields,
                outcome=outcome,
                match_names=module_names,
            )


def _row_module_paths(row: FactRow) -> tuple[tuple[str, ...], ...]:
    paths = list(_row_paths(row, include_module=True))
    module_names = list(row.match_names)
    moduletype_name = row.fields.get("moduletype_name")
    if isinstance(moduletype_name, str) and moduletype_name:
        module_names.append(moduletype_name)
        moduletype_owner = row.fields.get("moduletype_owner")
        root = moduletype_owner if isinstance(moduletype_owner, str) and moduletype_owner else row.program
        if root is not None:
            paths.append((root, f"TypeDef:{moduletype_name}"))
    for name in module_names:
        if name:
            paths.append((name,))
    return tuple(paths)


def _row_instance_paths(row: FactRow) -> tuple[tuple[str, ...], ...]:
    return _row_paths(row, include_module=False)


def _sequence_items(value: object) -> list[object] | None:
    if _is_object_sequence(value):
        return list(value)
    return None


def _string_items(value: object) -> list[str] | None:
    items = _sequence_items(value)
    if items is None:
        return None
    strings: list[str] = []
    for item in items:
        if not isinstance(item, str):
            return None
        strings.append(item)
    return strings


def _row_paths(row: FactRow, *, include_module: bool) -> tuple[tuple[str, ...], ...]:
    fields = row.fields
    paths: list[tuple[str, ...]] = []

    def add(value: object) -> None:
        parts = _string_items(value)
        if parts is not None:
            paths.append(tuple(parts))

    if include_module:
        add(fields.get("module_path"))
    add(fields.get("instance_path"))
    add(fields.get("path"))
    add(fields.get("qualified_path"))
    for key in ("alias_paths", "all_paths"):
        items = _sequence_items(fields.get(key))
        if items is not None:
            for item in items:
                add(item)
    call = _str_mapping(fields.get("call"))
    if call is not None:
        if include_module:
            add(call.get("module_path"))
        add(call.get("instance_path"))
    for call_key in ("write_call", "read_call", "definition_call"):
        nested = _str_mapping(fields.get(call_key))
        if nested is not None:
            if include_module:
                add(nested.get("module_path"))
            add(nested.get("instance_path"))
    return tuple(paths)


def _row_name_candidates(row: FactRow) -> tuple[str, ...]:
    fields = row.fields
    names: list[str] = []
    for key in ("name", "call_name", "formal_name", "function_name", "record_name", "interact_type"):
        value = fields.get(key)
        if isinstance(value, str) and value:
            names.append(value)
    return tuple(names)


def _matches_non_module_filters(
    row: FactRow,
    *,
    unit_key: str | None,
    name_folded: str | None,
    instance_folded: tuple[str, ...] | None,
    formal_folded: str | None,
    unresolved_only: bool,
) -> bool:
    if unit_key is not None and row.owner != unit_key:
        return False
    if instance_folded is not None and not any(
        _path_has_prefix(path, instance_folded) for path in _row_instance_paths(row)
    ):
        return False
    if name_folded is not None and not any(fold_identifier(name) == name_folded for name in _row_name_candidates(row)):
        return False
    if formal_folded is not None:
        formal = row.fields.get("formal_name")
        if not isinstance(formal, str) or fold_identifier(formal) != formal_folded:
            return False
    return not (unresolved_only and (row.outcome is None or row.outcome.kind not in _UNRESOLVED_KINDS))


def _matches_module_filter(row: FactRow, selector: ModuleSelector) -> bool:
    return module_selector_matches_paths(selector, _row_module_paths(row))


def _split_project(project: SattLineProject | ProjectIndex) -> tuple[SattLineProject | None, ProjectIndex]:
    return _split_project_object(project)


def _split_project_object(project: object) -> tuple[SattLineProject | None, ProjectIndex]:
    if isinstance(project, SattLineProject):
        return project, project.index
    if isinstance(project, ProjectIndex):
        return None, project
    raise TypeError(f"expected SattLineProject or ProjectIndex, got {type(project).__name__}")


def _rows_for_family(
    family: FactFamily,
    index: ProjectIndex,
    catalog: Sequence[_UnitRecord],
    *,
    unit_key: str | None,
    budget: StorageBudget | None,
    instance_selector: tuple[str, ...] | None,
    instance_display: str,
    formal: str | None,
) -> tuple[Iterator[FactRow], bool, str | None]:
    if family is FactFamily.STORAGE_INVENTORY:
        expansion = _storage_expansion(index, unit_key, budget)
        _validate_instance(expansion, instance_selector, instance_display)
        return _storage_rows(index, expansion, catalog), expansion.budget_exhausted, None
    if family is FactFamily.PARAMETER_BINDINGS:
        expansion = _storage_expansion(index, unit_key, budget)
        _validate_instance(expansion, instance_selector, instance_display)
        formal_folded = _validate_formal(expansion, formal)
        moduletype_names = instance_moduletype_names(
            (instance.path, instance.moduletype_name) for instance in expansion.inventory.instances
        )
        return (
            _binding_rows(expansion, catalog, moduletype_names),
            expansion.budget_exhausted,
            formal_folded,
        )
    expansion = _storage_expansion(index, unit_key, budget)
    _validate_instance(expansion, instance_selector, instance_display)
    facts = _semantic_facts(index, unit_key, budget)
    if family is FactFamily.SEMANTIC_FACTS:
        rows = _semantic_fact_rows(facts)
    elif family is FactFamily.JOURNAL_FACTS:
        rows = _journal_rows(facts)
    elif family is FactFamily.EVENT_FACTS:
        rows = _event_rows(facts)
    else:
        rows = _call_argument_rows(index, facts, unit_key)
    return rows, expansion.budget_exhausted, None


def query_facts(
    project: SattLineProject | ProjectIndex,
    family: FactFamily | str,
    *,
    unit: str | None = None,
    module: str | Sequence[str] | None = None,
    name: str | None = None,
    instance: str | Sequence[str] | None = None,
    formal: str | None = None,
    unresolved_only: bool = False,
    limit: int | None = None,
    budget: StorageBudget | None = None,
) -> FactQueryResult:
    """Query one policy-free project fact family.

    ``family`` selects one of the six fact families. ``unit`` scopes the query
    to one loaded unit; an unknown unit raises :class:`FactQueryError`.
    ``module``, ``name``, ``instance``, ``formal`` and ``unresolved_only`` are
    optional filters. Unknown units, instances, formals, and module selector
    names raise :class:`FactQueryError`; a valid filter that matches no rows
    returns an empty successful result. ``limit`` stops row projection early
    and reports whether more matching rows remained, while ``budget`` still
    requires the underlying storage expansion and reports ``budget_exhausted``.
    """
    project_value, index = _split_project(project)
    resolved_family = _parse_family(family)
    if limit is not None and limit < 1:
        raise FactQueryError("limit must be 1 or greater")
    if formal is not None and resolved_family is not FactFamily.PARAMETER_BINDINGS:
        raise FactQueryError("formal selector applies only to family 'parameter-bindings'")
    catalog = _unit_catalog(index)
    unit_record = _resolve_unit(project_value, catalog, unit) if unit is not None else None
    unit_key = unit_record.owner if unit_record is not None else None
    try:
        module_selector = None if module is None else parse_module_selector(module)
    except ValueError as exc:
        raise FactQueryError(str(exc)) from None
    module_class: str | None = None
    if module_selector is not None:
        programs = index.programs_by_unit()
        scoped_programs = {key: program for key, program in programs.items() if unit_key is None or key == unit_key}
        known_paths = known_selector_paths(index, scoped_programs, all_programs=programs)
        module_class = classify_module_selector(module_selector, known_paths)
        if module_class == "unknown":
            raise FactQueryError(f"module selector {module_selector.display!r} is not in the loaded graph")
    instance_selector = _parse_path_selector(instance, label="instance")
    instance_display = _display_selector(instance)
    name_folded = None if name is None else fold_identifier(name)
    rows_iter, budget_exhausted, formal_folded = _rows_for_family(
        resolved_family,
        index,
        catalog,
        unit_key=unit_key,
        budget=budget,
        instance_selector=instance_selector,
        instance_display=instance_display,
        formal=formal,
    )
    instance_folded = None if instance_selector is None else _folded_path(instance_selector)
    selected: list[FactRow] = []
    limit_truncated = False
    other_candidates = False
    for row in rows_iter:
        if not _matches_non_module_filters(
            row,
            unit_key=unit_key,
            name_folded=name_folded,
            instance_folded=instance_folded,
            formal_folded=formal_folded,
            unresolved_only=unresolved_only,
        ):
            continue
        if module_selector is not None and not _matches_module_filter(row, module_selector):
            other_candidates = True
            continue
        if limit is not None and len(selected) >= limit:
            limit_truncated = True
            break
        selected.append(row)
    if module_selector is not None and not selected:
        if module_class == "relaxed":
            raise FactQueryError(f"module selector {module_selector.display!r} is not in the loaded graph")
        if module_class == "exact" and other_candidates:
            raise FactQueryError(
                f"module selector {module_selector.display!r} names a known module or module type, "
                f"but no {resolved_family.value} row has a matching module or instance path"
            )
    return FactQueryResult(
        family=resolved_family,
        rows=tuple(selected),
        budget_exhausted=budget_exhausted,
        limit=limit,
        limit_truncated=limit_truncated,
        expansion_required=True,
    )


def _location_text(source: str | None, line: int | None, column: int | None) -> str:
    if source is None:
        return "-"
    if line is None:
        return source
    if column is None:
        return f"{source}:{line}"
    return f"{source}:{line}:{column}"


def _text_value(key: str, value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float)):
        return str(value)
    parts = _string_items(value)
    if parts is not None:
        if key in {"path", "instance_path", "module_path", "qualified_path", "variable_path", "field_path"}:
            return ".".join(parts)
        return ",".join(parts)
    items = _sequence_items(value)
    if items is None:
        return None
    nested: list[str] = []
    for item in items:
        segments = _string_items(item)
        if segments is None:
            return None
        nested.append(".".join(segments))
    return ";".join(nested)
