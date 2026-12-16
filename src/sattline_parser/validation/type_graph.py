"""Record and datatype field resolution for validation and analyzers.

The graph is built from the file's ``DATATYPE`` definitions plus the builtin
record field specifications. It answers "what is the datatype of this field
path?" without deciding whether an access is legal; callers apply the rules.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from functools import cache

from sattline_parser.builtins.records import BUILTIN_RECORD_SPECS
from sattline_parser.models.ast_model import BasePicture, DataType, ScalarDatatype, Variable
from sattline_parser.models.walk import unit_declarations
from sattline_parser.names import fold_identifier

type OwnerKey = tuple[str | None, str | None, str | None]
_LOCAL_OWNER: OwnerKey = ("local", None, None)
_BUILTIN_OWNER: OwnerKey = ("builtin", None, None)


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
    return RecordDef(name=datatype.name, fields_by_key=fields, owner=owner)


def _datatype_owner(datatype: DataType, *, local: bool) -> OwnerKey:
    if local:
        return ("local", datatype.origin_file, datatype.origin_lib)
    return ("external", datatype.origin_file, datatype.origin_lib)


@dataclass(frozen=True, slots=True)
class RecordDef:
    """A record datatype and its fields, keyed by folded field name.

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


type RecordResolver = Callable[[str, OwnerKey], RecordDef | None]


def make_record_def(datatype: DataType, owner: OwnerKey) -> RecordDef:
    """Build a :class:`RecordDef` for *datatype* owned by *owner*."""
    return _record_def(datatype, owner)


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
    ) -> None:
        self._records_by_key = records_by_key
        #: Names declared more than once in the same file. Two shapes are two
        #: valid readings, so both a missing field and a field's datatype are
        #: unproven rather than whichever definition happened to be read last.
        self._duplicated_names = duplicated_names
        self._owner_records = owner_records or {}
        self._record_resolver = record_resolver
        self._local_owners = local_owners
        self._context_owners = context_owners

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
            # An empty builtin spec is a declared name whose shape is not
            # transcribed, so its fields stay unproven.
            records[fold_identifier(datatype_name)] = RecordDef(
                name=datatype_name,
                fields_by_key=fields,
                shape_known=bool(fields),
                owner=_BUILTIN_OWNER,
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
        """
        records: dict[str, RecordDef] = dict(cls._builtin_records())
        owner_records: dict[tuple[OwnerKey, str], RecordDef] = {}

        def resolve_owner(datatype: DataType, local: bool) -> OwnerKey:
            if owner_of is not None:
                return owner_of(datatype, local)
            return _datatype_owner(datatype, local=local)

        for datatype in fallback:
            owner = resolve_owner(datatype, False)
            record = _record_def(datatype, owner)
            key = fold_identifier(datatype.name)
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
            owner = resolve_owner(datatype, True)
            local_owners.add(owner)
            record = _record_def(datatype, owner)
            records[key] = record
            owner_records[(owner, key)] = record
        return cls(
            records,
            frozenset(duplicated),
            owner_records,
            record_resolver=record_resolver,
            local_owners=frozenset(local_owners),
        )

    def with_context_owners(self, owners: Iterable[OwnerKey]) -> TypeGraph:
        """Return a graph that also resolves records in the given contexts.

        Used by an expanded module-type instance whose defining unit supplies
        local record shapes while mapped actuals come from the invoking unit.
        """
        return TypeGraph(
            self._records_by_key,
            self._duplicated_names,
            self._owner_records,
            record_resolver=self._record_resolver,
            local_owners=self._local_owners,
            context_owners=tuple(owners),
        )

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

    def record_in_context(self, type_name: str, owner: OwnerKey | None = None) -> RecordDef | None:
        """Resolve a record in its owner unit, or in the visible table at root."""
        key = fold_identifier(type_name)
        if self._duplicated_for(owner, key):
            return None
        if owner is None:
            visible = self._records_by_key.get(key)
            if visible is not None:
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
        builtin = self._builtin_records().get(key)
        if builtin is not None:
            return builtin
        if owner[0] == "local":
            return self._records_by_key.get(key)
        visible = self._records_by_key.get(key)
        if visible is not None and visible.owner[0] != "local":
            return visible
        return None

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
        """
        if isinstance(root_type, ScalarDatatype):
            yield ()
            return

        stack: list[tuple[str, tuple[str, ...], frozenset[str], OwnerKey | None]] = [(root_type, (), frozenset(), None)]

        while stack:
            type_name, prefix, ancestors, owner = stack.pop()
            type_key = fold_identifier(type_name)
            record = self.record_in_context(type_name, owner)
            if record is None or not record.fields_by_key or type_key in ancestors:
                yield prefix
                continue

            next_ancestors = ancestors | {type_key}
            for field in record.fields_by_key.values():
                new_prefix = (*prefix, field.name)
                if isinstance(field.datatype, ScalarDatatype):
                    yield new_prefix
                else:
                    stack.append((str(field.datatype), new_prefix, next_ancestors, record.owner))

    def iter_all_addressable_paths(self, root_var: Variable) -> Iterator[tuple[str, ...]]:
        """Expand leaf paths for a variable's declared datatype."""
        yield from self.iter_leaf_field_paths(root_var.datatype)


__all__ = ["FieldDef", "OwnerKey", "RecordDef", "RecordResolver", "TypeGraph", "make_record_def"]
