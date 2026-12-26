"""Record and datatype field resolution for validation and analyzers.

The internal :class:`TypeGraph` is the single canonical implementation. It is
built from a file's ``DATATYPE`` definitions plus the builtin record field
specifications, and it answers record and field questions without deciding
whether an access is legal. Callers apply language rules.

The public :class:`RecordGraph` is a read-only facade over that same
implementation. It exposes immutable public record, field, shape, and owner
types and reports lookup results through the shared
:mod:`sattline_parser.outcomes` model. Internal owner keys, raw record maps,
and resolver callbacks stay behind the facade.

A record shape is one of five kinds:

* ``DECLARED``: a record declared in a source unit, with a known shape.
* ``BUILTIN``: a builtin record with a transcribed field table.
* ``FIELDLESS``: a known builtin type with no fields (``ArrayObject``).
* ``OPAQUE``: a builtin handle type whose fields are unproven (``tObject``,
  ``QueueObject``).
* ``UNTRANSCRIBED``: a declared builtin record whose field table is not
  modelled (``ByteRecord``, ``ComliMessage``, ``PidType``).

A missing field on a known shape is unresolved. Access on an opaque,
untranscribed, or unknown shape is unproven, never an unknown-field fact.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from functools import cache

from sattline_parser.builtins.records import (
    BUILTIN_RECORD_SPECS,
    FIELDLESS_BUILTIN_RECORD_NAMES,
    OPAQUE_BUILTIN_RECORD_NAMES,
)
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    ScalarDatatype,
    SourceSpan,
    Variable,
)
from sattline_parser.models.walk import unit_declarations
from sattline_parser.names import fold_identifier
from sattline_parser.outcomes import (
    OutcomeCandidate,
    OutcomeKind,
    OutcomeOrigin,
    OutcomeReason,
    ResolutionOutcome,
)
from sattline_parser.validation.leaf_expansion import (
    LeafExpansion,
    LeafExpansionIssue,
    LeafExpansionOptions,
    LeafOrder,
    expand_leaf_paths_for_key,
)

type OwnerKey = tuple[str | None, str | None, str | None]
_LOCAL_OWNER: OwnerKey = ("local", None, None)
_BUILTIN_OWNER: OwnerKey = ("builtin", None, None)

#: Maximum leaf expansion entries cached on one immutable graph instance.
LEAF_EXPANSION_CACHE_LIMIT = 256

#: Maximum public record conversions cached on one graph instance.
PUBLIC_RECORD_CACHE_LIMIT = 256

_FIELDLESS_KEYS = frozenset(fold_identifier(name) for name in FIELDLESS_BUILTIN_RECORD_NAMES)
_OPAQUE_KEYS = frozenset(fold_identifier(name) for name in OPAQUE_BUILTIN_RECORD_NAMES)


class RecordOwnerKind(StrEnum):
    """The public kind of a record owner."""

    LOCAL = "local"
    DEPENDENCY = "dependency"
    UNIT = "unit"
    BUILTIN = "builtin"


@dataclass(frozen=True, slots=True)
class RecordOwner:
    """Public opaque owner of a record, identified by unit, library, and kind."""

    unit: str | None = None
    library: str | None = None
    kind: RecordOwnerKind | None = None


class RecordShapeKind(StrEnum):
    """The closed set of record shape facts."""

    DECLARED = "declared"
    BUILTIN = "builtin"
    FIELDLESS = "fieldless"
    OPAQUE = "opaque"
    UNTRANSCRIBED = "untranscribed"


@dataclass(frozen=True, slots=True)
class RecordShape:
    """Known-shape facts for one record type."""

    kind: RecordShapeKind
    shape_known: bool

    @property
    def declared(self) -> bool:
        return self.kind is RecordShapeKind.DECLARED

    @property
    def builtin(self) -> bool:
        return self.kind is RecordShapeKind.BUILTIN

    @property
    def fieldless(self) -> bool:
        return self.kind is RecordShapeKind.FIELDLESS

    @property
    def opaque(self) -> bool:
        return self.kind is RecordShapeKind.OPAQUE

    @property
    def untranscribed(self) -> bool:
        return self.kind is RecordShapeKind.UNTRANSCRIBED

    @property
    def fields_known(self) -> bool:
        """Whether the field list can decide a missing field."""
        return self.shape_known


def variable_modifiers(variable: Variable) -> tuple[str, ...]:
    """Active modifiers of a variable in source order, deduplicated.

    This is the single modifier derivation shared by the public field graph,
    index definitions, and storage locations. It preserves the written
    ``attribute_order`` first and then adds any remaining active flags in the
    established fixed order.
    """
    active: list[str] = []
    if variable.global_var:
        active.append("global")
    for attribute in variable.attribute_order:
        if attribute not in active:
            active.append(attribute)
    flags = (
        ("const", variable.const),
        ("state", variable.state),
        ("opsave", variable.opsave),
        ("secure", variable.secure),
    )
    for name, enabled in flags:
        if enabled and name not in active:
            active.append(name)
    return tuple(active)


def merge_modifiers(base: tuple[str, ...], extra: tuple[str, ...]) -> tuple[str, ...]:
    """Merge modifier tuples in order, keeping the first occurrence of each."""
    merged = list(base)
    for modifier in extra:
        if modifier not in merged:
            merged.append(modifier)
    return tuple(merged)


@dataclass(frozen=True, slots=True)
class FieldDef:
    """One field of a record datatype."""

    name: str
    datatype: ScalarDatatype | str
    state: bool | None = False
    const: bool | None = False
    variable: Variable | None = None

    @property
    def datatype_text(self) -> str:
        """The datatype as text, matching :attr:`Variable.datatype_text`."""
        return self.datatype.value if isinstance(self.datatype, ScalarDatatype) else str(self.datatype)

    @property
    def modifiers(self) -> tuple[str, ...]:
        """Active modifiers in source order, derived through one helper."""
        if self.variable is not None:
            return variable_modifiers(self.variable)
        active: list[str] = []
        if self.const:
            active.append("const")
        if self.state:
            active.append("state")
        return tuple(active)


def field_modifiers(field_def: FieldDef) -> tuple[str, ...]:
    """Active modifiers of a record field in source order."""
    return field_def.modifiers


@dataclass(frozen=True, slots=True)
class RecordField:
    """Immutable public field of a record type."""

    name: str
    datatype: ScalarDatatype | str
    state: bool | None = False
    const: bool | None = False
    modifiers: tuple[str, ...] = ()
    declaration: Variable | None = None

    @property
    def datatype_text(self) -> str:
        """The datatype as text."""
        return self.datatype.value if isinstance(self.datatype, ScalarDatatype) else str(self.datatype)

    @property
    def span(self) -> SourceSpan | None:
        """The field declaration span when the field is source declared."""
        return None if self.declaration is None else self.declaration.declaration_span


@dataclass(frozen=True, slots=True)
class RecordType:
    """Immutable public record type, its owner, shape, and ordered fields."""

    name: str
    owner: RecordOwner
    shape: RecordShape
    fields: tuple[RecordField, ...]
    span: SourceSpan | None = None

    def field(self, field_name: str) -> RecordField | None:
        """Return the field matching *field_name* under the language fold."""
        key = fold_identifier(field_name)
        for field in self.fields:
            if fold_identifier(field.name) == key:
                return field
        return None

    @property
    def field_names(self) -> tuple[str, ...]:
        """Field spellings in source order."""
        return tuple(field.name for field in self.fields)


@dataclass(frozen=True, slots=True)
class RecordResolution:
    """Result of resolving one record type through the shared outcome model."""

    outcome: ResolutionOutcome
    record: RecordType | None = None
    owner: RecordOwner | None = None

    @property
    def kind(self) -> OutcomeKind:
        return self.outcome.kind

    @property
    def reason(self) -> OutcomeReason:
        return self.outcome.reason

    @property
    def resolved(self) -> bool:
        """Whether a record type was selected, locally or by inheritance."""
        return self.record is not None

    @property
    def ambiguous(self) -> bool:
        return self.outcome.kind is OutcomeKind.AMBIGUOUS

    @property
    def unproven(self) -> bool:
        return self.outcome.kind is OutcomeKind.UNPROVEN

    @property
    def candidates(self) -> tuple[OutcomeCandidate, ...]:
        """Explicit ambiguity candidates, empty unless ambiguous."""
        return self.outcome.candidates


@dataclass(frozen=True, slots=True)
class FieldResolution:
    """Result of resolving one field on a record through the shared outcomes."""

    outcome: ResolutionOutcome
    field: RecordField | None = None
    record: RecordType | None = None
    owner: RecordOwner | None = None

    @property
    def kind(self) -> OutcomeKind:
        return self.outcome.kind

    @property
    def reason(self) -> OutcomeReason:
        return self.outcome.reason

    @property
    def resolved(self) -> bool:
        """Whether a field was selected."""
        return self.field is not None

    @property
    def ambiguous(self) -> bool:
        return self.outcome.kind is OutcomeKind.AMBIGUOUS

    @property
    def unproven(self) -> bool:
        return self.outcome.kind is OutcomeKind.UNPROVEN

    @property
    def candidates(self) -> tuple[OutcomeCandidate, ...]:
        """Explicit ambiguity candidates, empty unless ambiguous."""
        return self.outcome.candidates


@dataclass(frozen=True, slots=True)
class FieldPathResolution:
    """Result of resolving an ordered field path on a record type."""

    outcome: ResolutionOutcome
    fields: tuple[RecordField, ...] = ()
    owner: RecordOwner | None = None

    @property
    def kind(self) -> OutcomeKind:
        return self.outcome.kind

    @property
    def reason(self) -> OutcomeReason:
        return self.outcome.reason

    @property
    def resolved(self) -> bool:
        """Whether the whole path resolved."""
        return self.outcome.kind in {OutcomeKind.RESOLVED, OutcomeKind.INHERITED}

    @property
    def candidates(self) -> tuple[OutcomeCandidate, ...]:
        """Explicit ambiguity candidates, empty unless ambiguous."""
        return self.outcome.candidates


@dataclass(frozen=True, slots=True)
class _RecordCandidate:
    record: RecordDef | None
    candidates: tuple[RecordDef, ...] = ()
    ambiguous: bool = False


def _record_def(datatype: DataType, owner: OwnerKey) -> RecordDef:
    """A declared record's fields, keyed by folded field name, with a known shape."""
    fields: dict[str, FieldDef] = {}
    for field in datatype.var_list:
        definition = FieldDef(
            name=field.name,
            datatype=field.datatype,
            state=field.state,
            const=field.const,
            variable=field,
        )
        fields[fold_identifier(definition.name)] = definition
    return RecordDef(
        name=datatype.name,
        fields_by_key=fields,
        shape_known=True,
        owner=owner,
        shape_kind=RecordShapeKind.DECLARED,
        declaration_span=datatype.declaration_span,
    )


def _datatype_owner(datatype: DataType, *, local: bool) -> OwnerKey:
    if local:
        return ("local", datatype.origin_file, datatype.origin_lib)
    return ("external", datatype.origin_file, datatype.origin_lib)


@dataclass(frozen=True, slots=True)
class RecordDef:
    """Internal record datatype and its fields, keyed by folded field name.

    ``shape_known`` distinguishes a declared shape from a transcribed one. A
    record declared in a file, or loaded from a dependency, has a known shape
    even when it declares zero fields: every field it omits is provably absent.
    A builtin record spec with no field table is declared but not modelled, so a
    field access through it is unproven rather than a typo.

    ``owner`` identifies the defining unit, so a nested record field resolves
    its datatype in that unit instead of a same-named record visible at the
    referencing site.
    """

    name: str
    fields_by_key: dict[str, FieldDef]
    shape_known: bool = True
    owner: OwnerKey = _LOCAL_OWNER
    shape_kind: RecordShapeKind = RecordShapeKind.DECLARED
    declaration_span: SourceSpan | None = None


type RecordResolver = Callable[[str, OwnerKey], RecordDef | None]


@dataclass(frozen=True, slots=True)
class _PublicRecordCacheEntry:
    """One cached public record conversion and the field mapping it used."""

    record: RecordDef
    fields_snapshot: tuple[tuple[str, FieldDef], ...]
    public_record: RecordType


def _same_record_fields(
    snapshot: tuple[tuple[str, FieldDef], ...],
    fields_by_key: Mapping[str, FieldDef],
) -> bool:
    """Whether a record field mapping still matches a cached snapshot."""
    if len(snapshot) != len(fields_by_key):
        return False
    return all(
        cached_key == key and cached_field is field
        for (cached_key, cached_field), (key, field) in zip(snapshot, fields_by_key.items(), strict=True)
    )


def make_record_def(datatype: DataType, owner: OwnerKey) -> RecordDef:
    """Build a :class:`RecordDef` for *datatype* owned by *owner*."""
    return _record_def(datatype, owner)


def _builtin_shape_kind(key: str, fields: Mapping[str, FieldDef]) -> tuple[RecordShapeKind, bool]:
    if key in _FIELDLESS_KEYS:
        return RecordShapeKind.FIELDLESS, True
    if key in _OPAQUE_KEYS:
        return RecordShapeKind.OPAQUE, False
    if fields:
        return RecordShapeKind.BUILTIN, True
    return RecordShapeKind.UNTRANSCRIBED, False


_INTERNAL_TO_PUBLIC_KIND: dict[str, RecordOwnerKind] = {
    "local": RecordOwnerKind.LOCAL,
    "external": RecordOwnerKind.DEPENDENCY,
    "unit": RecordOwnerKind.UNIT,
    "builtin": RecordOwnerKind.BUILTIN,
}
_PUBLIC_TO_INTERNAL_KIND: dict[RecordOwnerKind, str] = {
    RecordOwnerKind.LOCAL: "local",
    RecordOwnerKind.DEPENDENCY: "external",
    RecordOwnerKind.UNIT: "unit",
    RecordOwnerKind.BUILTIN: "builtin",
}


def _public_kind(kind: str | None) -> RecordOwnerKind:
    return _INTERNAL_TO_PUBLIC_KIND.get(kind or "", RecordOwnerKind.LOCAL)


def _internal_kind(kind: RecordOwnerKind) -> str:
    return _PUBLIC_TO_INTERNAL_KIND[kind]


def _owner_key_of(owner: RecordOwner) -> OwnerKey:
    kind = _internal_kind(owner.kind if owner.kind is not None else RecordOwnerKind.LOCAL)
    if kind == "builtin":
        return _BUILTIN_OWNER
    return (kind, owner.unit, owner.library)


def _owner_text_public(owner: RecordOwner) -> str:
    if owner.unit is not None:
        return owner.unit
    kind = owner.kind if owner.kind is not None else RecordOwnerKind.LOCAL
    return kind.value


class TypeGraph:
    """Case-insensitive graph of record datatypes.

    Backed by the file's ``DATATYPE`` definitions, where each field is a
    :class:`Variable` in ``DataType.var_list``, plus the builtin record specs.
    """

    def __init__(
        self,
        records_by_key: dict[str, RecordDef],
        duplicated_names: frozenset[str] = frozenset(),
        owner_records: dict[tuple[OwnerKey, str], RecordDef] | None = None,
        *,
        record_resolver: RecordResolver | None = None,
        local_owners: frozenset[OwnerKey] = frozenset(),
        context_owners: tuple[OwnerKey, ...] = (),
        local_candidates: Mapping[str, tuple[RecordDef, ...]] | None = None,
        extra_owners: frozenset[OwnerKey] = frozenset(),
        public_owners: Mapping[OwnerKey, RecordOwner] | None = None,
        declared_record_keys: frozenset[str] = frozenset(),
        visibility_incomplete: bool = False,
    ) -> None:
        self._records_by_key = records_by_key
        #: Record names the unit or its loaded visibility actually declared,
        #: without builtin transcriptions. A partial visibility can shadow a
        #: builtin name with a declaration from an unloaded dependency.
        self._declared_record_keys = declared_record_keys
        self._visibility_incomplete = visibility_incomplete
        #: Names declared more than once in the same file. Two shapes are two
        #: valid readings, so both a missing field and a field's datatype are
        #: unproven rather than whichever definition happened to be read last.
        self._duplicated_names = duplicated_names
        self._owner_records = owner_records or {}
        self._record_resolver = record_resolver
        self._local_owners = local_owners
        self._context_owners = context_owners
        self._local_candidates = dict(local_candidates or {})
        self._extra_owners = extra_owners
        self._public_owners = dict(public_owners or {})
        self.graph_token = object()
        self._leaf_cache: OrderedDict[object, object] = OrderedDict()
        self._public_record_cache: OrderedDict[int, _PublicRecordCacheEntry] = OrderedDict()
        self._unproven_records: OrderedDict[int, tuple[RecordDef, RecordDef]] = OrderedDict()

    @staticmethod
    @cache
    def _builtin_records() -> dict[str, RecordDef]:
        records: dict[str, RecordDef] = {}
        for datatype_name, field_specs in BUILTIN_RECORD_SPECS.items():
            fields = {
                fold_identifier(field_name): FieldDef(
                    name=field_name,
                    datatype=datatype,
                    state=None,
                    const=None,
                )
                for field_name, datatype in field_specs
            }
            key = fold_identifier(datatype_name)
            # An empty builtin spec is a declared name whose shape is not
            # transcribed, so its fields stay unproven. The fieldless and
            # opaque native record names stay distinct.
            shape_kind, shape_known = _builtin_shape_kind(key, fields)
            records[key] = RecordDef(
                name=datatype_name,
                fields_by_key=fields,
                shape_known=shape_known,
                owner=_BUILTIN_OWNER,
                shape_kind=shape_kind,
            )
        return records

    @classmethod
    def from_datatypes(
        cls,
        datatypes: Iterable[DataType],
        *,
        fallback: Iterable[DataType] = (),
        owner_of: Callable[[DataType, bool], OwnerKey] | None = None,
        record_resolver: RecordResolver | None = None,
        extra_owners: Iterable[OwnerKey] = (),
        public_owners: Mapping[OwnerKey, RecordOwner] | None = None,
        record_def_builder: Callable[[DataType, OwnerKey], RecordDef] | None = None,
        visibility_incomplete: bool = False,
    ) -> TypeGraph:
        """Build a graph with declared records above the builtin transcriptions.

        ``datatypes`` are the definitions the caller owns, for example the file's
        own ``DATATYPE`` declarations. ``fallback`` are definitions that must not
        shadow them, for example loaded dependencies. A name declared more than
        once in ``datatypes`` has two shapes and is unproven; a ``fallback``
        definition of the same name is replaced, not counted as a duplicate.

        A declared record wins over a builtin transcription of the same name,
        because the transcription carries field datatypes only: it cannot state
        a ``State``, ``Const``, or ``OpSave`` modifier, so it is not evidence
        against the declaration. The builtin shape is the fallback for a name no
        loaded file declares.

        ``owner_of`` assigns each datatype its defining-owner key, and
        ``record_resolver`` resolves a record name in a defining owner's context
        instead of falling back to a same-named record in the root visible table.
        ``record_def_builder`` lets one validation load share immutable record
        definitions across units; it constructs through :func:`make_record_def`.
        """
        records: dict[str, RecordDef] = dict(cls._builtin_records())
        owner_records: dict[tuple[OwnerKey, str], RecordDef] = {}
        local_candidates: dict[str, list[RecordDef]] = {}
        declared_record_keys: set[str] = set()

        def build_record(datatype: DataType, owner: OwnerKey) -> RecordDef:
            if record_def_builder is not None:
                return record_def_builder(datatype, owner)
            return _record_def(datatype, owner)

        def resolve_owner(datatype: DataType, local: bool) -> OwnerKey:
            if owner_of is not None:
                return owner_of(datatype, local)
            return _datatype_owner(datatype, local=local)

        for datatype in fallback:
            owner = resolve_owner(datatype, False)
            record = build_record(datatype, owner)
            key = fold_identifier(datatype.name)
            declared_record_keys.add(key)
            records[key] = record
            owner_records[(owner, key)] = record
        seen: set[str] = set()
        duplicated: set[str] = set()
        local_owners: set[OwnerKey] = set()
        for datatype in datatypes:
            key = fold_identifier(datatype.name)
            if key in seen:
                duplicated.add(key)
            seen.add(key)
            declared_record_keys.add(key)
            owner = resolve_owner(datatype, True)
            local_owners.add(owner)
            record = build_record(datatype, owner)
            records[key] = record
            owner_records[(owner, key)] = record
            local_candidates.setdefault(key, []).append(record)
        return cls(
            records,
            frozenset(duplicated),
            owner_records,
            record_resolver=record_resolver,
            local_owners=frozenset(local_owners),
            local_candidates={key: tuple(value) for key, value in local_candidates.items()},
            extra_owners=frozenset(extra_owners),
            public_owners=public_owners,
            declared_record_keys=frozenset(declared_record_keys),
            visibility_incomplete=visibility_incomplete,
        )

    def with_context_owners(self, owners: Iterable[OwnerKey]) -> TypeGraph:
        """Return a graph that also resolves records in the given contexts.

        Used by an expanded module-type instance whose defining unit supplies
        local record shapes while mapped actuals come from the invoking unit.
        The returned graph has its own expansion cache.
        """
        return TypeGraph(
            self._records_by_key,
            self._duplicated_names,
            self._owner_records,
            record_resolver=self._record_resolver,
            local_owners=self._local_owners,
            context_owners=tuple(owners),
            local_candidates=self._local_candidates,
            extra_owners=self._extra_owners,
            public_owners=self._public_owners,
            declared_record_keys=self._declared_record_keys,
            visibility_incomplete=self._visibility_incomplete,
        )

    def leaf_cache_get(self, key: object) -> object | None:
        value = self._leaf_cache.get(key)
        if value is not None:
            self._leaf_cache.move_to_end(key)
        return value

    def leaf_cache_put(self, key: object, value: object) -> None:
        self._leaf_cache[key] = value
        self._leaf_cache.move_to_end(key)
        while len(self._leaf_cache) > LEAF_EXPANSION_CACHE_LIMIT:
            self._leaf_cache.popitem(last=False)

    def merge_modifiers(self, base: tuple[str, ...], extra: tuple[str, ...]) -> tuple[str, ...]:
        """Merge two modifier tuples through the shared ordering helper."""
        return merge_modifiers(base, extra)

    def _duplicated_for(self, owner: OwnerKey | None, key: str) -> bool:
        if key not in self._duplicated_names:
            return False
        return owner is None or owner[0] == "local" or owner in self._local_owners

    @property
    def context_owner(self) -> OwnerKey | None:
        """The first owner context, when a graph resolves caller records."""
        return self._context_owners[0] if self._context_owners else None

    def owner_key_for_unit(self, mapping_key: str) -> OwnerKey | None:
        """The owner key for a project unit mapping key, when this graph knows it."""
        key: OwnerKey = ("unit", mapping_key, None)
        if key in self._local_owners:
            return key
        if any(owner == key for owner, _name in self._owner_records):
            return key
        if self._record_resolver is not None:
            return key
        return None

    def _unproven_incomplete_record(self, type_name: str, record: RecordDef) -> RecordDef:
        """A builtin transcription an incomplete dependency set may shadow."""
        del type_name
        key = id(record)
        cached = self._unproven_records.get(key)
        if cached is not None:
            self._unproven_records.move_to_end(key)
            return cached[1]
        unproven = RecordDef(
            name=record.name,
            fields_by_key={},
            shape_known=False,
            owner=record.owner,
            shape_kind=RecordShapeKind.UNTRANSCRIBED,
            declaration_span=record.declaration_span,
        )
        self._unproven_records[key] = (record, unproven)
        self._unproven_records.move_to_end(key)
        while len(self._unproven_records) > PUBLIC_RECORD_CACHE_LIMIT:
            self._unproven_records.popitem(last=False)
        return unproven

    def record_in_context(self, type_name: str, owner: OwnerKey | None = None) -> RecordDef | None:
        """Resolve a record in its owner unit, or in the visible table at root."""
        key = fold_identifier(type_name)
        if self._duplicated_for(owner, key):
            return None
        if owner is None:
            visible = self._records_by_key.get(key)
            if visible is not None:
                if self._visibility_incomplete and visible.owner[0] == "builtin":
                    return self._unproven_incomplete_record(type_name, visible)
                return visible
            if self._record_resolver is not None:
                for context_owner in self._context_owners:
                    resolved = self._record_resolver(type_name, context_owner)
                    if resolved is not None:
                        return resolved
            return None
        record = self._owner_records.get((owner, key))
        if record is not None:
            return record
        if owner[0] == "builtin":
            return self._builtin_records().get(key)
        if self._record_resolver is not None:
            resolved = self._record_resolver(type_name, owner)
            if resolved is not None:
                return resolved
            return self._builtin_records().get(key)
        visible = self._records_by_key.get(key)
        if owner[0] == "local":
            return visible
        if visible is not None and visible.owner[0] != "local":
            return visible
        return self._builtin_records().get(key)

    def resolve_record_candidate(self, type_name: str, owner: OwnerKey | None) -> _RecordCandidate:
        key = fold_identifier(type_name)
        if self._duplicated_for(owner, key):
            candidates = self._local_candidates.get(key, ())
            if len(candidates) >= 2:
                return _RecordCandidate(record=None, candidates=candidates, ambiguous=True)
        if owner is not None and owner[0] != "builtin" and self._record_resolver is None:
            known_owner = (
                owner in self._local_owners
                or owner in self._context_owners
                or owner in self._extra_owners
                or any(owner == record_owner for record_owner, _name in self._owner_records)
            )
            if not known_owner:
                return _RecordCandidate(record=None)
        record = self.record_in_context(type_name, owner)
        return _RecordCandidate(record=record)

    def known_owner_keys(self) -> tuple[OwnerKey, ...]:
        keys: set[OwnerKey] = set(self._local_owners)
        keys.update(self._context_owners)
        keys.update(self._extra_owners)
        keys.update(owner for owner, _name in self._owner_records)
        keys.add(_BUILTIN_OWNER)
        return tuple(sorted(keys, key=lambda item: (item[0] or "", item[1] or "", item[2] or "")))

    def _public_owner_matches(self, key: OwnerKey, wanted: RecordOwner) -> bool:
        owner = self.public_owner_for_key(key)
        if wanted.kind is not None and owner.kind is not wanted.kind:
            return False
        if wanted.unit is not None and (
            owner.unit is None or fold_identifier(owner.unit) != fold_identifier(wanted.unit)
        ):
            return False
        if wanted.library is not None:
            if owner.library is None:
                if wanted.unit is None:
                    return False
            elif fold_identifier(owner.library) != fold_identifier(wanted.library):
                return False
        return True

    def owner_key_for_public(
        self,
        owner: RecordOwner | None,
        *,
        unit: str | None = None,
        library: str | None = None,
    ) -> OwnerKey | None:
        if owner is not None and (unit is not None or library is not None):
            raise ValueError("pass either an owner or unit/library, not both")
        public = owner
        if public is None:
            if unit is None and library is None:
                return None
            public = RecordOwner(unit=unit, library=library)
        known = self.known_owner_keys()
        if public.kind is not None:
            key = _owner_key_of(public)
            if key in known:
                return key
            matches = [candidate for candidate in known if self._public_owner_matches(candidate, public)]
            if matches:
                return sorted(matches, key=lambda item: (item[1] or "", item[2] or ""))[0]
            return key
        if public.unit is None and public.library is None:
            return None
        priority = {
            RecordOwnerKind.UNIT: 0,
            RecordOwnerKind.LOCAL: 1,
            RecordOwnerKind.DEPENDENCY: 2,
            RecordOwnerKind.BUILTIN: 3,
        }
        matches = [key for key in known if self._public_owner_matches(key, public)]
        if matches:
            return min(
                matches,
                key=lambda item: (
                    priority.get(self.public_owner_for_key(item).kind or RecordOwnerKind.LOCAL, 4),
                    item[1] or "",
                    item[2] or "",
                ),
            )
        if public.unit is None:
            return None
        if self._record_resolver is not None:
            return ("unit", public.unit, public.library)
        return ("local", public.unit, public.library)

    def public_owner_for_key(self, owner: OwnerKey | None) -> RecordOwner:
        if owner is None:
            return RecordOwner(kind=RecordOwnerKind.LOCAL)
        mapped = self._public_owners.get(owner)
        if mapped is not None:
            return mapped
        return RecordOwner(unit=owner[1], library=owner[2], kind=_public_kind(owner[0]))

    def _public_owner_outcome_fields(self, owner: OwnerKey) -> tuple[str, str | None, str | None]:
        public = self.public_owner_for_key(owner)
        return _owner_text_public(public), public.unit, public.library

    def candidate_for_record(self, record: RecordDef) -> OutcomeCandidate:
        owner_text, unit, library = self._public_owner_outcome_fields(record.owner)
        return OutcomeCandidate(
            target=record.name,
            owner=owner_text,
            library=library,
            unit=unit,
            path=(record.name,),
            span=record.declaration_span,
        )

    def _public_field(self, field_def: FieldDef) -> RecordField:
        return RecordField(
            name=field_def.name,
            datatype=field_def.datatype,
            state=field_def.state,
            const=field_def.const,
            modifiers=field_def.modifiers,
            declaration=field_def.variable,
        )

    def _public_record(self, record: RecordDef) -> RecordType:
        key = id(record)
        cached = self._public_record_cache.get(key)
        if cached is not None and _same_record_fields(cached.fields_snapshot, record.fields_by_key):
            self._public_record_cache.move_to_end(key)
            return cached.public_record
        fields_snapshot = tuple(record.fields_by_key.items())
        shape = RecordShape(kind=record.shape_kind, shape_known=record.shape_known)
        public_record = RecordType(
            name=record.name,
            owner=self.public_owner_for_key(record.owner),
            shape=shape,
            fields=tuple(self._public_field(field) for _field_key, field in fields_snapshot),
            span=record.declaration_span,
        )
        self._public_record_cache[key] = _PublicRecordCacheEntry(
            record=record,
            fields_snapshot=fields_snapshot,
            public_record=public_record,
        )
        self._public_record_cache.move_to_end(key)
        while len(self._public_record_cache) > PUBLIC_RECORD_CACHE_LIMIT:
            self._public_record_cache.popitem(last=False)
        return public_record

    def _inherited_record_origin(self, record: RecordDef) -> OutcomeOrigin:
        owner_text, unit, library = self._public_owner_outcome_fields(record.owner)
        return OutcomeOrigin(
            owner=owner_text,
            library=library,
            unit=unit,
            target=record.name,
            path=(record.name,),
            span=record.declaration_span,
        )

    def _record_inherited(self, record: RecordDef, requested: OwnerKey | None) -> bool:
        if record.owner[0] == "builtin":
            return False
        if requested is None:
            return record.owner[0] == "external"
        return record.owner != requested

    def lookup_record(
        self,
        type_name: str,
        *,
        owner: RecordOwner | None = None,
        unit: str | None = None,
        library: str | None = None,
    ) -> RecordResolution:
        """Resolve a record type with explicit owner context through outcomes.

        Local declarations win over a selected dependency, and a selected
        dependency wins over a builtin transcription. Duplicate local records
        return an ambiguous outcome with every candidate.
        """
        owner_key = self.owner_key_for_public(owner, unit=unit, library=library)
        requested = self.public_owner_for_key(owner_key)
        candidate = self.resolve_record_candidate(type_name, owner_key)
        if candidate.ambiguous:
            candidates = tuple(self.candidate_for_record(item) for item in candidate.candidates)
            outcome = ResolutionOutcome(
                kind=OutcomeKind.AMBIGUOUS,
                reason=OutcomeReason.AMBIGUOUS_CANDIDATES,
                target=type_name,
                owner=_owner_text_public(requested),
                unit=requested.unit,
                library=requested.library,
                candidates=candidates,
                path=(type_name,),
                detail=f"ambiguous local record {type_name!r}",
            )
            return RecordResolution(outcome=outcome, record=None, owner=requested)
        record = candidate.record
        if record is None:
            outcome = ResolutionOutcome(
                kind=OutcomeKind.UNRESOLVED,
                reason=OutcomeReason.UNKNOWN_DATATYPE,
                target=type_name,
                owner=_owner_text_public(requested),
                unit=requested.unit,
                library=requested.library,
                path=(type_name,),
                detail=f"unknown record datatype {type_name!r}",
            )
            return RecordResolution(outcome=outcome, record=None, owner=requested)
        public_record = self._public_record(record)
        owner_text, record_unit, record_library = self._public_owner_outcome_fields(record.owner)
        if self._record_inherited(record, owner_key):
            origin = self._inherited_record_origin(record)
            outcome = ResolutionOutcome(
                kind=OutcomeKind.INHERITED,
                target=record.name,
                owner=owner_text,
                unit=record_unit,
                library=record_library,
                inherited_from=origin,
                path=(record.name,),
                span=record.declaration_span,
                provenance=(origin,),
            )
        else:
            outcome = ResolutionOutcome(
                kind=OutcomeKind.RESOLVED,
                target=record.name,
                owner=owner_text,
                unit=record_unit,
                library=record_library,
                path=(record.name,),
                span=record.declaration_span,
            )
        return RecordResolution(outcome=outcome, record=public_record, owner=public_record.owner)

    def lookup_field(
        self,
        record_type: str,
        field_name: str,
        *,
        owner: RecordOwner | None = None,
        unit: str | None = None,
        library: str | None = None,
    ) -> FieldResolution:
        """Resolve one field on a record with explicit owner context.

        A missing field on a known shape is unresolved. Access on an unknown,
        opaque, or untranscribed shape is unproven rather than unknown-field.
        """
        record_resolution = self.lookup_record(record_type, owner=owner, unit=unit, library=library)
        base = record_resolution.outcome
        if record_resolution.record is None:
            if base.kind is OutcomeKind.AMBIGUOUS:
                outcome = replace(
                    base,
                    target=field_name,
                    path=(*base.path, field_name),
                    field=field_name,
                    detail=f"ambiguous record {record_type!r} has no selected shape",
                )
                return FieldResolution(
                    outcome=outcome,
                    field=None,
                    record=None,
                    owner=record_resolution.owner,
                )
            outcome = replace(
                base,
                kind=OutcomeKind.UNPROVEN,
                reason=OutcomeReason.UNKNOWN_DATATYPE,
                target=field_name,
                path=(*base.path, field_name),
                field=field_name,
                detail=f"record datatype {record_type!r} is unknown",
            )
            return FieldResolution(outcome=outcome, field=None, record=None, owner=record_resolution.owner)
        record = record_resolution.record
        base_owner = record.owner
        owner_text = _owner_text_public(base_owner)
        record_unit = base_owner.unit
        record_library = base_owner.library
        if record.shape.kind is RecordShapeKind.OPAQUE:
            outcome = ResolutionOutcome(
                kind=OutcomeKind.UNPROVEN,
                reason=OutcomeReason.UNPROVEN_SHAPE,
                target=field_name,
                owner=owner_text,
                unit=record_unit,
                library=record_library,
                path=(record.name, field_name),
                field=field_name,
                span=record.span,
                detail=f"opaque record type {record.name!r} has no field shape",
            )
            return FieldResolution(outcome=outcome, field=None, record=record, owner=record.owner)
        if record.shape.kind is RecordShapeKind.UNTRANSCRIBED:
            outcome = ResolutionOutcome(
                kind=OutcomeKind.UNPROVEN,
                reason=OutcomeReason.UNMODELED_RECORD,
                target=field_name,
                owner=owner_text,
                unit=record_unit,
                library=record_library,
                path=(record.name, field_name),
                field=field_name,
                span=record.span,
                detail=f"record shape for {record.name!r} is not modelled",
            )
            return FieldResolution(outcome=outcome, field=None, record=record, owner=record.owner)
        field = record.field(field_name)
        if field is None:
            outcome = ResolutionOutcome(
                kind=OutcomeKind.UNRESOLVED,
                reason=OutcomeReason.UNKNOWN_FIELD,
                target=field_name,
                owner=owner_text,
                unit=record_unit,
                library=record_library,
                path=(record.name, field_name),
                field=field_name,
                span=record.span,
                detail=f"unknown field {field_name!r} on record {record.name!r}",
            )
            return FieldResolution(outcome=outcome, field=None, record=record, owner=record.owner)
        if base.kind is OutcomeKind.INHERITED:
            outcome = ResolutionOutcome(
                kind=OutcomeKind.INHERITED,
                target=field.name,
                owner=owner_text,
                unit=record_unit,
                library=record_library,
                inherited_from=base.inherited_from,
                path=(record.name, field.name),
                field=field.name,
                span=field.span,
                datatype=field.datatype_text,
                const=field.const,
                state=field.state,
                provenance=base.provenance,
            )
        else:
            outcome = ResolutionOutcome(
                kind=OutcomeKind.RESOLVED,
                target=field.name,
                owner=owner_text,
                unit=record_unit,
                library=record_library,
                path=(record.name, field.name),
                field=field.name,
                span=field.span,
                datatype=field.datatype_text,
                const=field.const,
                state=field.state,
            )
        return FieldResolution(outcome=outcome, field=field, record=record, owner=record.owner)

    def lookup_field_path(
        self,
        root_type: ScalarDatatype | str,
        field_names: tuple[str, ...] | list[str],
        *,
        owner: RecordOwner | None = None,
        unit: str | None = None,
        library: str | None = None,
    ) -> FieldPathResolution:
        """Resolve an ordered field path, switching owner at each record."""
        requested_key = self.owner_key_for_public(owner, unit=unit, library=library)
        requested_owner = self.public_owner_for_key(requested_key)
        names = tuple(field_names)
        if not names:
            outcome = ResolutionOutcome(
                kind=OutcomeKind.RESOLVED,
                target=root_type.value if isinstance(root_type, ScalarDatatype) else str(root_type),
                owner=_owner_text_public(requested_owner),
                unit=requested_owner.unit,
                library=requested_owner.library,
            )
            return FieldPathResolution(outcome=outcome, fields=(), owner=requested_owner)
        current_type: ScalarDatatype | str = root_type
        current_owner: RecordOwner | None = requested_owner
        resolved_fields: list[RecordField] = []
        inherited_from: OutcomeOrigin | None = None
        for index, field_name in enumerate(names):
            prefix = names[: index + 1]
            if isinstance(current_type, ScalarDatatype):
                outcome = ResolutionOutcome(
                    kind=OutcomeKind.UNRESOLVED,
                    reason=OutcomeReason.UNKNOWN_FIELD,
                    target=field_name,
                    owner=_owner_text_public(requested_owner),
                    unit=requested_owner.unit,
                    library=requested_owner.library,
                    path=prefix,
                    field=field_name,
                    detail=f"field access on scalar datatype {current_type.value!r}",
                )
                return FieldPathResolution(
                    outcome=outcome,
                    fields=tuple(resolved_fields),
                    owner=requested_owner,
                )
            if index == 0:
                field_resolution = self.lookup_field(
                    str(current_type),
                    field_name,
                    owner=owner,
                    unit=unit,
                    library=library,
                )
            else:
                field_resolution = self.lookup_field(
                    str(current_type),
                    field_name,
                    owner=current_owner,
                )
            if field_resolution.field is None:
                failure = field_resolution.outcome
                outcome = replace(
                    failure,
                    path=prefix,
                    field=field_name,
                    target=field_name if failure.target is None else failure.target,
                )
                return FieldPathResolution(
                    outcome=outcome,
                    fields=tuple(resolved_fields),
                    owner=field_resolution.owner,
                )
            if inherited_from is None and field_resolution.outcome.kind is OutcomeKind.INHERITED:
                inherited_from = field_resolution.outcome.inherited_from
            resolved_fields.append(field_resolution.field)
            current_type = field_resolution.field.datatype
            current_owner = field_resolution.owner
        final_field = resolved_fields[-1]
        final_record_owner = current_owner if current_owner is not None else requested_owner
        owner_text = _owner_text_public(final_record_owner)
        if inherited_from is not None:
            outcome = ResolutionOutcome(
                kind=OutcomeKind.INHERITED,
                target=final_field.name,
                owner=owner_text,
                unit=final_record_owner.unit,
                library=final_record_owner.library,
                inherited_from=inherited_from,
                path=names,
                field=final_field.name,
                span=final_field.span,
                datatype=final_field.datatype_text,
                const=final_field.const,
                state=final_field.state,
                provenance=(inherited_from,),
            )
        else:
            outcome = ResolutionOutcome(
                kind=OutcomeKind.RESOLVED,
                target=final_field.name,
                owner=owner_text,
                unit=final_record_owner.unit,
                library=final_record_owner.library,
                path=names,
                field=final_field.name,
                span=final_field.span,
                datatype=final_field.datatype_text,
                const=final_field.const,
                state=final_field.state,
            )
        return FieldPathResolution(outcome=outcome, fields=tuple(resolved_fields), owner=final_record_owner)

    def resolve_field_path(
        self,
        root_type: ScalarDatatype | str,
        field_names: tuple[str, ...] | list[str],
        *,
        owner: OwnerKey | None = None,
    ) -> tuple[FieldDef, ...] | None:
        """Resolve an entire field path, changing owner context at each record."""
        if not field_names:
            return ()
        current: ScalarDatatype | str = root_type
        current_owner: OwnerKey | None = owner
        fields: list[FieldDef] = []
        for field_name in field_names:
            if isinstance(current, ScalarDatatype):
                return None
            record = self.record_in_context(str(current), current_owner)
            if record is None:
                return None
            field = record.fields_by_key.get(fold_identifier(field_name))
            if field is None:
                return None
            fields.append(field)
            current = field.datatype
            current_owner = record.owner
        return tuple(fields)

    @classmethod
    def from_basepicture(cls, bp: BasePicture) -> TypeGraph:
        records, _moduletypes = unit_declarations(bp)
        return cls.from_datatypes(records)

    def has_record(self, type_name: str) -> bool:
        return fold_identifier(type_name) in self._records_by_key

    def has_known_fields(self, type_name: str) -> bool:
        """True when the record's shape is modelled well enough to judge a field.

        A declared record has a known shape even with zero fields, so an omitted
        field there is a typo. An empty builtin spec is declared but not
        modelled, and a name declared more than once has more than one valid
        shape, so in those two cases a missing field is unproven rather than
        absent.
        """
        key = fold_identifier(type_name)
        if key in self._duplicated_names:
            return False
        record = self._records_by_key.get(key)
        return record is not None and record.shape_known

    def record(self, type_name: str) -> RecordDef | None:
        return self._records_by_key.get(fold_identifier(type_name))

    def field(self, record_type: str, field_name: str) -> FieldDef | None:
        """The field, or ``None`` when it is absent or the shape is unproven.

        A name declared more than once has more than one valid shape, so a field
        present in only the last definition is not evidence: the field's
        datatype is unproven and its access cannot be type-checked.
        """
        record = self.record_in_context(record_type)
        if record is None:
            return None
        return record.fields_by_key.get(fold_identifier(field_name))

    def field_type(self, record_type: str, field_name: str) -> ScalarDatatype | str | None:
        field = self.field(record_type, field_name)
        return field.datatype if field is not None else None

    def iter_leaf_field_paths(self, root_type: ScalarDatatype | str) -> Iterator[tuple[str, ...]]:
        """Yield field paths from a type down to leaf (simple) datatypes.

        A simple datatype yields the empty path. A record yields paths such as
        ``("I", "WT001", "value")``. Unknown external types and cycles are
        treated as leaves so expansion always terminates.

        This legacy helper routes through the shared leaf expansion core. Its
        historical traversal order is preserved by the ``LEGACY`` option, while
        the public expansion operation uses documented source order and issue
        reporting.
        """
        expansion = expand_leaf_paths_for_key(
            self,
            root_type,
            owner_key=None,
            options=LeafExpansionOptions(
                order=LeafOrder.LEGACY,
                emit_terminal_paths=True,
            ),
        )
        for leaf in expansion.leaves:
            yield leaf.path

    def iter_all_addressable_paths(self, root_var: Variable) -> Iterator[tuple[str, ...]]:
        """Expand leaf paths for a variable's declared datatype."""
        yield from self.iter_leaf_field_paths(root_var.datatype)


class RecordGraph:
    """Read-only public facade for one canonical internal type graph.

    Every lookup and expansion delegates to :class:`TypeGraph`; this class only
    converts owners and results to the public vocabulary. Public signatures do
    not expose internal owner keys, raw record maps, or resolver callbacks.
    """

    __slots__ = ("_graph",)
    _graph: TypeGraph

    def __init__(self) -> None:
        raise TypeError("build RecordGraph with from_datatypes or from_basepicture")

    @classmethod
    def from_datatypes(
        cls,
        datatypes: Iterable[DataType],
        *,
        fallback: Iterable[DataType] = (),
        owner_of: Callable[[DataType, bool], RecordOwner] | None = None,
    ) -> RecordGraph:
        """Build a public graph from declarations with explicit public owners."""
        internal_owner_of: Callable[[DataType, bool], OwnerKey] | None = None
        if owner_of is not None:

            def convert(datatype: DataType, local: bool) -> OwnerKey:
                owner = owner_of(datatype, local)
                return _owner_key_of(owner)

            internal_owner_of = convert
        return record_graph_from_core(
            TypeGraph.from_datatypes(
                datatypes,
                fallback=fallback,
                owner_of=internal_owner_of,
            )
        )

    @classmethod
    def from_basepicture(cls, bp: BasePicture) -> RecordGraph:
        """Build a public graph from one parsed picture."""
        return record_graph_from_core(TypeGraph.from_basepicture(bp))

    @property
    def owners(self) -> tuple[RecordOwner, ...]:
        """Every concrete owner known to this graph, sorted deterministically."""
        return tuple(self._graph.public_owner_for_key(key) for key in self._graph.known_owner_keys())

    def lookup_record(
        self,
        type_name: str,
        *,
        owner: RecordOwner | None = None,
        unit: str | None = None,
        library: str | None = None,
    ) -> RecordResolution:
        """Resolve a record type with explicit owner context through outcomes."""
        return self._graph.lookup_record(type_name, owner=owner, unit=unit, library=library)

    def lookup_field(
        self,
        record_type: str,
        field_name: str,
        *,
        owner: RecordOwner | None = None,
        unit: str | None = None,
        library: str | None = None,
    ) -> FieldResolution:
        """Resolve one field on a record with explicit owner context."""
        return self._graph.lookup_field(record_type, field_name, owner=owner, unit=unit, library=library)

    def lookup_field_path(
        self,
        root_type: ScalarDatatype | str,
        field_names: tuple[str, ...] | list[str],
        *,
        owner: RecordOwner | None = None,
        unit: str | None = None,
        library: str | None = None,
    ) -> FieldPathResolution:
        """Resolve one ordered field path, switching owner at each record."""
        return self._graph.lookup_field_path(
            root_type,
            field_names,
            owner=owner,
            unit=unit,
            library=library,
        )


def record_graph_from_core(graph: TypeGraph) -> RecordGraph:
    """Module-internal factory from a canonical internal graph."""
    instance = RecordGraph.__new__(RecordGraph)
    object.__setattr__(instance, "_graph", graph)
    return instance


def canonical_record_graph_core(graph: RecordGraph) -> TypeGraph:
    """Module-internal access to the canonical graph behind a public facade."""
    core = object.__getattribute__(graph, "_graph")
    if not isinstance(core, TypeGraph):
        raise TypeError("record graph facade does not wrap a TypeGraph")
    return core


def expand_leaf_paths(
    graph: RecordGraph,
    root_type: ScalarDatatype | str,
    *,
    owner: RecordOwner | None = None,
    unit: str | None = None,
    library: str | None = None,
    field_path: tuple[str, ...] = (),
    max_depth: int | None = None,
    order: LeafOrder = LeafOrder.SOURCE,
    on_issue: Callable[[LeafExpansionIssue], None] | None = None,
) -> LeafExpansion:
    """Expand one root type into leaf paths with structured issue evidence.

    Issue order is deterministic: depth-first in record field source order for
    ``LeafOrder.SOURCE``, or the historical helper order for
    ``LeafOrder.LEGACY``. ``on_issue`` is a policy-free callback invoked once
    per issue in that recorded order; cached results replay the same issues.
    """
    core = canonical_record_graph_core(graph)
    owner_key = core.owner_key_for_public(owner, unit=unit, library=library)
    options = LeafExpansionOptions(
        order=order,
        max_depth=max_depth,
        field_path=tuple(field_path),
    )
    expansion = expand_leaf_paths_for_key(core, root_type, owner_key=owner_key, options=options)
    if on_issue is not None:
        for issue in expansion.issues:
            on_issue(issue)
    return expansion


__all__ = [
    "LEAF_EXPANSION_CACHE_LIMIT",
    "PUBLIC_RECORD_CACHE_LIMIT",
    "FieldDef",
    "FieldPathResolution",
    "FieldResolution",
    "OwnerKey",
    "RecordDef",
    "RecordField",
    "RecordGraph",
    "RecordOwner",
    "RecordOwnerKind",
    "RecordResolution",
    "RecordResolver",
    "RecordShape",
    "RecordShapeKind",
    "RecordType",
    "TypeGraph",
    "field_modifiers",
    "make_record_def",
    "merge_modifiers",
    "variable_modifiers",
]
