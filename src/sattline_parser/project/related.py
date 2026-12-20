"""Deterministic query-by-example over project ASTs.

The anchor selects one parsed node. Matching dimensions describe observable
structure, never a relevance score. Results are ordered by dimension, unit and
source position.
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TypeGuard

from sattline_parser.ast import BasePicture, FrameModule, ModuleTypeDef, SingleModule, SourceSpan, walk
from sattline_parser.models._reflection import dataclass_field_value
from sattline_parser.models.semantics import semantic_fingerprint
from sattline_parser.names import fold_identifier
from sattline_parser.source_io import decode_source_bytes

from .locate import LocatedEntity
from .models import SattLineProgram
from .project import SattLineProject

__all__ = [
    "SHAPE_VERSION",
    "RelatedDimension",
    "RelatedEvidence",
    "RelatedMatch",
    "RelatedRequest",
    "RelatedResult",
    "SourceSpanAnchor",
    "find_related",
    "normalize_shape",
]

SHAPE_VERSION = "ast-shape.v1"


class RelatedDimension(StrEnum):
    SHAPE = "shape"
    FINGERPRINT = "fingerprint"
    TARGET = "target"


@dataclass(frozen=True, slots=True)
class SourceSpanAnchor:
    unit: str
    line: int
    column: int | None = None


@dataclass(frozen=True, slots=True)
class RelatedRequest:
    anchor: SourceSpanAnchor
    dimensions: tuple[RelatedDimension, ...] = (RelatedDimension.SHAPE, RelatedDimension.TARGET)
    limit: int | None = None

    def __post_init__(self) -> None:
        if not self.dimensions:
            raise ValueError("at least one dimension is required")
        if self.limit is not None and self.limit <= 0:
            raise ValueError("limit must be positive")


@dataclass(frozen=True, slots=True)
class RelatedEvidence:
    dimension: RelatedDimension
    value: str


@dataclass(frozen=True, slots=True)
class RelatedMatch:
    entity: LocatedEntity
    evidence: tuple[RelatedEvidence, ...]


@dataclass(frozen=True, slots=True)
class RelatedResult:
    anchor: LocatedEntity
    matches: tuple[RelatedMatch, ...]
    total_before_limit: int


@dataclass(frozen=True, slots=True)
class _NodeRecord:
    program: SattLineProgram
    node: object
    span: SourceSpan
    path: tuple[str, ...]
    order: int


def _module_name(node: object) -> str | None:
    if isinstance(node, (ModuleTypeDef, SingleModule, FrameModule)):
        candidate = dataclass_field_value(node, "name")
        if isinstance(candidate, str):
            return candidate
    return None


def _is_object_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, Mapping)


def _is_object_sequence(value: object) -> TypeGuard[list[object] | tuple[object, ...]]:
    return isinstance(value, (list, tuple))


def _shape_mapping(mapping: Mapping[object, object]) -> object:
    pairs = sorted((str(key), _normal_shape(item)) for key, item in mapping.items())
    return ("map", tuple(pairs))


def _shape_sequence(sequence: Sequence[object]) -> object:
    return ("seq", tuple(_normal_shape(item) for item in sequence))


def _normal_shape(value: object) -> object:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        fields: list[tuple[str, object]] = []
        for field in dataclasses.fields(value):
            if field.name in {"span", "_immutable_leaf"}:
                continue
            fields.append((field.name, _normal_shape(dataclass_field_value(value, field.name))))
        return (type(value).__name__, tuple(fields))
    if _is_object_mapping(value):
        return _shape_mapping(value)
    if _is_object_sequence(value):
        return _shape_sequence(value)
    if value is None or isinstance(value, bool):
        return ("literal", value)
    if isinstance(value, (int, float, complex)):
        return ("number",)
    if isinstance(value, str):
        return ("string",)
    return (type(value).__name__,)


def normalize_shape(node: object) -> object:
    """Return the canonical versioned shape used for exact equality."""
    return (SHAPE_VERSION, _normal_shape(node))


def _shape_digest(shape: object) -> str:
    return hashlib.sha256(repr(shape).encode("utf-8")).hexdigest()


def _span(node: object) -> SourceSpan | None:
    if not dataclasses.is_dataclass(node) or isinstance(node, type):
        return None
    try:
        candidate = dataclass_field_value(node, "span")
    except AttributeError:
        return None
    return candidate if isinstance(candidate, SourceSpan) else None


def _records(program: SattLineProgram) -> list[_NodeRecord]:
    records: list[_NodeRecord] = []
    for order, event in enumerate(walk(program.code)):
        node = event.node
        span = _span(node)
        if span is None or isinstance(node, BasePicture):
            continue
        path = tuple(name for parent in event.parents if (name := _module_name(parent)) is not None)
        records.append(_NodeRecord(program, node, span, path, order))
    return records


def _offset_at(text: str, line: int, column: int) -> int:
    lines = text.splitlines(keepends=True)
    if line < 1 or line > len(lines):
        raise ValueError(f"line {line} is outside the unit source")
    start = sum(len(item) for item in lines[: line - 1])
    return start + column - 1


def _select_anchor(records: Sequence[_NodeRecord], *, line: int, column: int | None, text: str) -> _NodeRecord:
    if column is not None:
        offset = _offset_at(text, line, column)
        candidates = [record for record in records if record.span.start <= offset < record.span.end]
    else:
        line_start = _offset_at(text, line, 1)
        line_end = line_start + len(text[line_start:].splitlines(keepends=True)[0])
        candidates = [record for record in records if record.span.start < line_end and record.span.end > line_start]
    if not candidates:
        raise ValueError(f"no parsed entity contains {line}:{column if column is not None else 1}")
    return min(candidates, key=lambda record: (record.span.end - record.span.start, -record.order))


def _entity(record: _NodeRecord) -> LocatedEntity:
    return LocatedEntity(
        id=f"node:{record.program.name}:{type(record.node).__name__}:{record.span.start}:{record.span.end}",
        unit=record.program.name,
        kind=type(record.node).__name__,
        name=_module_name(record.node) or type(record.node).__name__,
        module_path=record.path,
        span=record.span,
        is_definition=isinstance(record.node, (ModuleTypeDef, SingleModule, FrameModule)),
    )


def find_related(project: SattLineProject, request: RelatedRequest) -> RelatedResult:
    programs = project.programs()
    wanted = fold_identifier(request.anchor.unit)
    matches_units = [item for item in programs.values() if fold_identifier(item.name) == wanted]
    if not matches_units:
        raise ValueError(f"unknown unit {request.anchor.unit!r}")
    program = matches_units[0]
    if program.source_path is None:
        raise ValueError("related search needs a source-backed unit")
    text = decode_source_bytes(program.source_path.read_bytes(), source_path=program.source_path, log_failures=False)
    own_records = _records(program)
    anchor_record = _select_anchor(own_records, line=request.anchor.line, column=request.anchor.column, text=text)
    anchor = _entity(anchor_record)
    shapes = normalize_shape(anchor_record.node)
    shape_digest = _shape_digest(shapes)
    fingerprint = semantic_fingerprint(anchor_record.node)
    fingerprint_digest = hashlib.sha256(fingerprint).hexdigest()
    anchored_at = anchor_record.span

    index = project.index
    target_key = None
    for reference in index.references_for(program.name):
        span = reference.span
        if span is not None and span.start <= anchored_at.start < span.end and reference.target_key is not None:
            target_key = reference.target_key
            break

    matches: list[RelatedMatch] = []
    seen = {anchor.id}
    for unit in sorted(programs):
        current = programs[unit]
        for record in _records(current):
            entity = _entity(record)
            if entity.id in seen:
                continue
            evidence: list[RelatedEvidence] = []
            if RelatedDimension.SHAPE in request.dimensions and normalize_shape(record.node) == shapes:
                evidence.append(RelatedEvidence(RelatedDimension.SHAPE, f"{SHAPE_VERSION}:{shape_digest}"))
            if RelatedDimension.FINGERPRINT in request.dimensions and semantic_fingerprint(record.node) == fingerprint:
                evidence.append(RelatedEvidence(RelatedDimension.FINGERPRINT, fingerprint_digest))
            if RelatedDimension.TARGET in request.dimensions and target_key is not None:
                for reference in index.references_for(unit):
                    if reference.target_key == target_key and reference.span == record.span:
                        evidence.append(RelatedEvidence(RelatedDimension.TARGET, target_key))
                        break
            if evidence:
                matches.append(RelatedMatch(entity, tuple(evidence)))
                seen.add(entity.id)
    matches.sort(
        key=lambda match: (match.entity.unit, match.entity.span.start if match.entity.span else -1, match.entity.kind)
    )
    total = len(matches)
    if request.limit is not None:
        matches = matches[: request.limit]
    return RelatedResult(anchor, tuple(matches), total)
