"""Deterministic entity location over a loaded project.

The index accelerates a fixed matching rule. It does not assign relevance:
evidence names the field and matching mode, and ordering follows the fixed
match classes below.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.names import fold_identifier
from sattline_parser.review import review_source_picture
from sattline_parser.source_io import decode_source_bytes

from .index import ProjectIndex
from .introspection import ResolvedDefinition, ResolvedReference
from .models import SattLineProgram
from .project import SattLineProject

__all__ = [
    "LocateEvidence",
    "LocateMatch",
    "LocateRequest",
    "LocateResult",
    "LocatedEntity",
    "MatchField",
    "MatchMode",
    "build_entity_index",
    "tokenize",
]


class MatchField(StrEnum):
    """The indexed field a query matched."""

    IDENTIFIER = "identifier"
    PATH = "path"
    COMMENT = "comment"
    LITERAL = "literal"


class MatchMode(StrEnum):
    """Closed set of deterministic matching modes."""

    EXACT = "exact"
    TOKEN = "token"  # nosec B105 - matching mode, not a credential
    SEGMENT = "segment"
    PREFIX = "prefix"


@dataclass(frozen=True, slots=True)
class LocateEvidence:
    field: MatchField
    mode: MatchMode
    query: str
    value: str


@dataclass(frozen=True, slots=True)
class LocatedEntity:
    """One addressable parser entity with original-source coordinates."""

    id: str
    unit: str
    kind: str
    name: str
    module_path: tuple[str, ...]
    span: SourceSpan | None
    is_definition: bool
    target_key: str | None = None

    @property
    def line(self) -> int | None:
        return None if self.span is None else self.span.line

    @property
    def column(self) -> int | None:
        return None if self.span is None else self.span.column


@dataclass(frozen=True, slots=True)
class LocateRequest:
    query: str
    unit: str | None = None
    module: str | None = None
    include_comments: bool = True
    include_literals: bool = True
    limit: int | None = None
    per_unit_limit: int = 20

    def __post_init__(self) -> None:
        if not self.query.strip():
            raise ValueError("query must not be empty")
        if self.limit is not None and self.limit <= 0:
            raise ValueError("limit must be positive")
        if self.per_unit_limit <= 0:
            raise ValueError("per_unit_limit must be positive")


@dataclass(frozen=True, slots=True)
class LocateMatch:
    entity: LocatedEntity
    evidence: tuple[LocateEvidence, ...]

    def to_json(self) -> dict[str, object]:
        span = self.entity.span
        return {
            "entity": {
                "id": self.entity.id,
                "unit": self.entity.unit,
                "kind": self.entity.kind,
                "name": self.entity.name,
                "module_path": list(self.entity.module_path),
                "definition": self.entity.is_definition,
                "target_key": self.entity.target_key,
                "start": None if span is None else span.start,
                "end": None if span is None else span.end,
                "line": self.entity.line,
                "column": self.entity.column,
            },
            "evidence": [
                {"field": item.field.value, "mode": item.mode.value, "query": item.query, "value": item.value}
                for item in self.evidence
            ],
        }


@dataclass(frozen=True, slots=True)
class LocateResult:
    request: LocateRequest
    matches: tuple[LocateMatch, ...]
    total_before_limit: int
    saturated_units: tuple[str, ...]

    def to_json(self) -> dict[str, object]:
        return {
            "query": self.request.query,
            "matches": [match.to_json() for match in self.matches],
            "total_before_limit": self.total_before_limit,
            "saturated_units": list(self.saturated_units),
        }


@dataclass(frozen=True, slots=True)
class _IndexedValue:
    field: MatchField
    value: str
    folded: str
    tokens: tuple[str, ...]


@dataclass(slots=True)
class _IndexRecord:
    entity: LocatedEntity
    values: list[_IndexedValue]


@dataclass(frozen=True, slots=True)
class EntityIndex:
    records: tuple[_IndexRecord, ...]
    by_id: Mapping[str, LocatedEntity]


def _is_token_char(char: str) -> bool:
    return char == "_" or char.isalnum() or ord(char) > 127


def tokenize(text: str) -> tuple[str, ...]:
    """Split indexable text at punctuation and whitespace, preserving CP1252 characters."""
    tokens: list[str] = []
    current: list[str] = []
    for char in text:
        if _is_token_char(char):
            current.append(char)
        elif current:
            tokens.append("".join(current))
            current.clear()
    if current:
        tokens.append("".join(current))
    return tuple(tokens)


def _values(field: MatchField, value: str) -> _IndexedValue | None:
    if not value:
        return None
    folded = fold_identifier(value)
    return _IndexedValue(field, value, folded, tuple(fold_identifier(token) for token in tokenize(value)))


def _entity_values(entity: LocatedEntity) -> list[_IndexedValue]:
    values: list[_IndexedValue] = []
    if entity.kind in {"comment", "literal"}:
        field = MatchField.COMMENT if entity.kind == "comment" else MatchField.LITERAL
        item = _values(field, entity.name)
        if item is not None:
            values.append(item)
    else:
        item = _values(MatchField.IDENTIFIER, entity.name)
        if item is not None:
            values.append(item)
    for segment in (entity.unit, *entity.module_path):
        item = _values(MatchField.PATH, segment)
        if item is not None:
            values.append(item)
    return values


def _definition_entity(definition: ResolvedDefinition) -> LocatedEntity:
    identifier = f"definition:{definition.key}"
    return LocatedEntity(
        id=identifier,
        unit=definition.program,
        kind=f"definition.{definition.kind.value}",
        name=definition.name,
        module_path=definition.module_path,
        span=definition.span,
        is_definition=True,
        target_key=definition.key,
    )


def _reference_entity(reference: ResolvedReference) -> LocatedEntity:
    start = None if reference.span is None else reference.span.start
    identifier = f"reference:{reference.owner}:{reference.kind.value}:{start}:{reference.text}"
    return LocatedEntity(
        id=identifier,
        unit=reference.program,
        kind=f"reference.{reference.kind.value}",
        name=reference.text,
        module_path=reference.module_path,
        span=reference.span,
        is_definition=False,
        target_key=reference.target_key,
    )


def _review_entities(program: SattLineProgram, source_text: str | None) -> Iterable[LocatedEntity]:
    source_path = program.source_path
    if source_path is None:
        return ()
    if source_text is None:
        source_text = decode_source_bytes(
            source_path.read_bytes(),
            source_path=source_path,
            log_failures=False,
        )
    document = review_source_picture(program.code, source_text, name=str(source_path))
    entities: list[LocatedEntity] = []
    for row in document.rows:
        detail: Mapping[str, object] = row.detail if row.detail is not None else {}
        if row.kind == "comment":
            content = detail.get("content")
            name = content if isinstance(content, str) else (row.comments[0] if row.comments else "")
            kind = "comment"
        elif row.kind == "expression" and "literal_type" in detail:
            name = row.written if row.written is not None else str(detail.get("value", ""))
            kind = "literal"
        else:
            if row.name is None:
                continue
            name = row.name
            kind = row.kind
        span = None
        if row.start is not None and row.end is not None and row.line is not None and row.column is not None:
            span = SourceSpan(row.start, row.end, row.line, row.column)
        module_path = () if row.module_path is None else tuple(row.module_path.split("/"))
        start = -1 if span is None else span.start
        entities.append(
            LocatedEntity(
                id=f"review:{program.name}:{row.kind}:{start}:{name}",
                unit=program.name,
                kind=kind,
                name=name,
                module_path=module_path,
                span=span,
                is_definition=kind in {"module", "module_instance"},
            )
        )
    return entities


def build_entity_index(
    project: SattLineProject,
    index: ProjectIndex,
    *,
    source_texts: Mapping[str, str] | None = None,
) -> EntityIndex:
    entities: list[LocatedEntity] = []
    programs = project.programs()
    for unit in sorted(programs):
        program = programs[unit]
        entities.extend(_definition_entity(definition) for definition in index.definitions_for(unit))
        entities.extend(_reference_entity(reference) for reference in index.references_for(unit))
        text = None if source_texts is None else source_texts.get(unit)
        entities.extend(_review_entities(program, text))
    unique: dict[str, LocatedEntity] = {}
    for entity in entities:
        unique.setdefault(entity.id, entity)
    records = tuple(_IndexRecord(entity, _entity_values(entity)) for entity in unique.values())
    return EntityIndex(records, {record.entity.id: record.entity for record in records})


def _query_values(query: str) -> tuple[str, tuple[str, ...]]:
    folded = fold_identifier(query)
    return folded, tuple(fold_identifier(token) for token in tokenize(query))


def _match_values(value: _IndexedValue, query: str, tokens: tuple[str, ...]) -> MatchMode | None:
    if value.folded == query:
        return MatchMode.EXACT
    if len(tokens) == 1:
        token = tokens[0]
        if any(candidate == token for candidate in value.tokens):
            return MatchMode.TOKEN
        if value.field is MatchField.PATH and any(
            fold_identifier(segment) == token for segment in value.value.split("/")
        ):
            return MatchMode.SEGMENT
        if value.field is MatchField.IDENTIFIER and any(candidate.startswith(token) for candidate in value.tokens):
            return MatchMode.PREFIX
    return None


_FIELD_ORDER = {
    MatchField.IDENTIFIER: 0,
    MatchField.PATH: 1,
    MatchField.COMMENT: 2,
    MatchField.LITERAL: 3,
}
_MODE_ORDER = {MatchMode.EXACT: 0, MatchMode.SEGMENT: 1, MatchMode.TOKEN: 2, MatchMode.PREFIX: 3}


def _sort_key(match: LocateMatch, module_filter: str | None) -> tuple[object, ...]:
    best = min(match.evidence, key=lambda item: (_FIELD_ORDER[item.field], _MODE_ORDER[item.mode]))
    entity = match.entity
    start = entity.span.start if entity.span is not None else 1 << 60
    prefix_match = module_filter is not None and ".".join(entity.module_path).startswith(module_filter)
    return (
        _FIELD_ORDER[best.field],
        _MODE_ORDER[best.mode],
        0 if entity.is_definition else 1,
        0 if module_filter is not None and tuple(entity.module_path) == tuple(module_filter.split(".")) else 1,
        0 if prefix_match else 1,
        entity.unit,
        start,
        entity.id,
    )


def locate(index: EntityIndex, request: LocateRequest) -> LocateResult:
    query, tokens = _query_values(request.query)
    module_filter = None if request.module is None else fold_identifier(request.module)
    raw: list[LocateMatch] = []
    for record in index.records:
        entity = record.entity
        if request.unit is not None and entity.unit != request.unit:
            continue
        if entity.kind == "comment" and not request.include_comments:
            continue
        if entity.kind == "literal" and not request.include_literals:
            continue
        if module_filter is not None:
            paths = (entity.module_path, (entity.unit,))
            if not any(fold_identifier(".".join(path)).startswith(module_filter) for path in paths):
                continue
        evidence: list[LocateEvidence] = []
        for value in record.values:
            mode = _match_values(value, query, tokens)
            if mode is not None:
                evidence.append(LocateEvidence(value.field, mode, request.query, value.value))
        if evidence:
            raw.append(LocateMatch(entity, tuple(evidence)))

    raw.sort(key=lambda match: _sort_key(match, request.module))
    total = len(raw)
    counts: dict[str, int] = defaultdict(int)
    saturated: set[str] = set()
    kept: list[LocateMatch] = []
    for match in raw:
        unit = match.entity.unit
        if counts[unit] >= request.per_unit_limit:
            saturated.add(unit)
            continue
        counts[unit] += 1
        kept.append(match)
    if request.limit is not None:
        kept = kept[: request.limit]
    return LocateResult(request, tuple(kept), total, tuple(sorted(saturated)))
