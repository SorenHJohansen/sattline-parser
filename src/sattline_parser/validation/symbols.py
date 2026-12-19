"""Typed lexical scopes and variable resolution for the strict validation pass.

A scope is an immutable declaration frame. It carries its owner, its module
path, its kind, folded declarations, mapping storage, generated sequence
capability records, parent link, and origin. Lookup follows the language rules:

* the base picture is the root scope;
* a single module starts a new boundary and does not inherit enclosing ordinary
  variables even though its parent link is kept;
* a frame is transparent, so lookup delegates to its parent and ignores the
  frame's own variable scope;
* a module-type definition starts its own scope;
* a module-type instance exposes its formal declarations, while its caller
  scope remains available through :attr:`Scope.caller_scope` for mapping
  sources.

Identifier identity uses the shared CP1252 fold and segment model. A period
inside a quoted segment is content, not a path separator.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING

from sattline_parser.models.ast_model import DataType, Variable
from sattline_parser.models.expressions import VarRef
from sattline_parser.models.identifiers import IdentifierSegment, parse_identifier_segments
from sattline_parser.names import fold_identifier

if TYPE_CHECKING:
    from sattline_parser.validation.sequence_declarations import GeneratedSequenceDeclaration
    from sattline_parser.validation.type_graph import TypeGraph

__all__ = [
    "DeclarationLookup",
    "Scope",
    "ScopeKind",
    "ScopeOrigin",
    "build_scope",
    "is_const_reference",
    "lookup_datatype",
    "resolve_var",
    "resolve_var_chain",
]


class ScopeKind(StrEnum):
    """The lexical role of one immutable scope."""

    BASE_PICTURE = "base_picture"
    SINGLE_MODULE = "single_module"
    FRAME = "frame"
    MODULE_TYPE = "module_type"
    MODULE_TYPE_INSTANCE = "module_type_instance"


class ScopeOrigin(StrEnum):
    """Where a scope's declarations originate."""

    SOURCE = "source"
    TARGET_VIEW = "target_view"


_BOUNDARY_KINDS = frozenset(
    {
        ScopeKind.SINGLE_MODULE,
        ScopeKind.MODULE_TYPE,
        ScopeKind.MODULE_TYPE_INSTANCE,
    }
)


@dataclass(frozen=True, slots=True, init=False)
class Scope:
    """One immutable declaration scope.

    ``declarations`` is an immutable mapping keyed by :func:`fold_identifier`.
    ``mappings`` holds the mapping-storage records that bind this scope's
    formals to their caller sources.
    """

    owner: str
    module_path: tuple[str, ...]
    kind: ScopeKind
    declarations: Mapping[str, Variable]
    mappings: tuple[object, ...]
    parent: Scope | None
    origin: ScopeOrigin
    parameters: frozenset[str]
    sequence_declarations: Mapping[str, GeneratedSequenceDeclaration]

    def __init__(
        self,
        parent: Scope | None = None,
        *,
        owner: str = "",
        module_path: tuple[str, ...] = (),
        kind: ScopeKind = ScopeKind.BASE_PICTURE,
        declarations: Mapping[str, Variable] | None = None,
        mappings: Sequence[object] = (),
        origin: ScopeOrigin = ScopeOrigin.SOURCE,
        parameters: Sequence[str] = (),
        sequence_declarations: Mapping[str, GeneratedSequenceDeclaration] | None = None,
    ) -> None:
        table: dict[str, Variable] = {}
        for name, variable in (declarations or {}).items():
            table.setdefault(fold_identifier(name), variable)
        object.__setattr__(self, "owner", owner)
        object.__setattr__(self, "module_path", tuple(module_path))
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "declarations", MappingProxyType(table))
        object.__setattr__(self, "mappings", tuple(mappings))
        object.__setattr__(self, "parent", parent)
        object.__setattr__(self, "origin", origin)
        object.__setattr__(self, "parameters", frozenset(fold_identifier(name) for name in parameters))
        object.__setattr__(
            self,
            "sequence_declarations",
            MappingProxyType(dict(sequence_declarations or {})),
        )

    @property
    def caller_scope(self) -> Scope | None:
        """The invoking scope of a module-type instance, otherwise ``None``."""
        if self.kind is ScopeKind.MODULE_TYPE_INSTANCE:
            return self.parent
        return None

    def lookup_declaration(self, segment: IdentifierSegment | str) -> tuple[Scope, Variable] | None:
        """Resolve the root declaration and the scope that declares it."""
        details = self.lookup_declaration_details(segment)
        if details.scope is None or details.variable is None:
            return None
        return details.scope, details.variable

    def lookup_declaration_details(self, segment: IdentifierSegment | str) -> DeclarationLookup:
        """Resolve a root declaration and classify blocked or missing names.

        Ordinary lookup skips a frame's own declarations and stops at a module
        boundary. When a declaration exists beyond that boundary, or only in a
        skipped frame, the result is blocked instead of absent so public callers
        can report a visibility failure separately from a missing name.
        """
        resolved_segment = _first_segment(segment)
        if resolved_segment is None:
            return DeclarationLookup()
        key = resolved_segment.folded
        hidden_frame: Scope | None = None
        current: Scope | None = self
        while current is not None:
            if current.kind is ScopeKind.FRAME:
                if current.declarations.get(key) is not None and hidden_frame is None:
                    hidden_frame = current
                current = current.parent
                continue
            found = current.declarations.get(key)
            if found is not None:
                return DeclarationLookup(scope=current, variable=found)
            if current.kind in _BOUNDARY_KINDS:
                ancestor = current.parent
                while ancestor is not None:
                    if ancestor.declarations.get(key) is not None:
                        return DeclarationLookup(blocked=True, blocked_scope=ancestor)
                    ancestor = ancestor.parent
                if hidden_frame is not None:
                    return DeclarationLookup(blocked=True, blocked_scope=hidden_frame)
                return DeclarationLookup()
            current = current.parent
        if hidden_frame is not None:
            return DeclarationLookup(blocked=True, blocked_scope=hidden_frame)
        return DeclarationLookup()

    def lookup_root(self, segment: IdentifierSegment | str) -> Variable | None:
        """Resolve the root declaration named by one identifier segment."""
        match = self.lookup_declaration(segment)
        return match[1] if match is not None else None

    def lookup_segments(
        self,
        segments: IdentifierSegment | str | Sequence[IdentifierSegment] | Sequence[str],
    ) -> Variable | None:
        """Resolve the root declaration of a segmented identifier path."""
        if isinstance(segments, (IdentifierSegment, str)):
            return self.lookup_root(segments)
        for segment in segments:
            resolved_segment = _first_segment(segment)
            if resolved_segment is not None:
                return self.lookup_root(resolved_segment)
        return None

    def lookup(self, name: str) -> Variable | None:
        """Resolve the root declaration of a possibly dotted or quoted name."""
        return self.lookup_segments(parse_identifier_segments(name))

    def declaration_scopes(self) -> tuple[Scope, ...]:
        """This scope followed by its parent chain, for ``GLOBAL`` climbs."""
        scopes: list[Scope] = []
        current: Scope | None = self
        while current is not None:
            scopes.append(current)
            current = current.parent
        return tuple(scopes)


@dataclass(frozen=True, slots=True)
class DeclarationLookup:
    """One root declaration lookup with an explicit blocked classification."""

    scope: Scope | None = None
    variable: Variable | None = None
    blocked: bool = False
    blocked_scope: Scope | None = None


def _first_segment(value: IdentifierSegment | str) -> IdentifierSegment | None:
    if isinstance(value, IdentifierSegment):
        return value if value.spelling else None
    parsed = parse_identifier_segments(value)
    for segment in parsed:
        if segment.spelling:
            return segment
    return None


def build_scope(parent: Scope | None, variables: Sequence[Variable]) -> Scope:
    """Flatten declarations into one flat base-picture scope.

    Duplicate folded names keep the first declaration. The recursive builder
    that constructs typed module scopes is
    :class:`sattline_parser.validation.scope_builder.ScopeBuilder`.
    """
    table: dict[str, Variable] = {}
    for variable in variables:
        table.setdefault(fold_identifier(variable.name), variable)
    return Scope(parent=parent, declarations=table)


def lookup_datatype(records: Mapping[str, DataType], datatype_text: str) -> DataType | None:
    """Look a record up in a table keyed by :func:`fold_identifier`.

    Identifier identity is the CP1252 byte fold, never full Unicode case
    folding, so the table key is the only lookup that can match.
    """
    return records.get(fold_identifier(datatype_text))


def _find_field(record: DataType, segment: IdentifierSegment | str) -> Variable | None:
    key = segment.folded if isinstance(segment, IdentifierSegment) else fold_identifier(segment)
    for variable in record.var_list:
        if fold_identifier(variable.name) == key:
            return variable
    return None


def resolve_var_chain(
    ref: VarRef,
    scope: Scope,
    records: Mapping[str, DataType],
    type_graph: TypeGraph | None = None,
) -> tuple[Variable, ...]:
    """Every variable a dotted reference resolves through, root first.

    An empty tuple means the reference does not resolve. The chain exists so a
    write rule can see a ``Const`` root: the leaf field of ``Rec.Field`` carries
    its own modifiers, not the root's.
    """
    segments = tuple(segment for segment in ref.segments if segment.spelling)
    if not segments:
        return ()
    current = scope.lookup_root(segments[0])
    if current is None:
        return ()
    if type_graph is not None:
        if len(segments) == 1:
            return (current,)
        chain_fields = type_graph.resolve_field_path(
            current.datatype,
            tuple(segment.spelling for segment in segments[1:]),
        )
        if chain_fields is None:
            return ()
        fields: list[Variable] = [current]
        for definition in chain_fields:
            if definition.variable is not None:
                fields.append(definition.variable)
            else:
                fields.append(
                    Variable(
                        name=definition.name,
                        datatype=definition.datatype,
                        state=definition.state,
                        const=definition.const,
                    )
                )
        return tuple(fields)
    chain = [current]
    for segment in segments[1:]:
        record = lookup_datatype(records, current.datatype_text)
        if record is None:
            return ()
        current = _find_field(record, segment)
        if current is None:
            return ()
        chain.append(current)
    return tuple(chain)


def resolve_var(
    ref: VarRef,
    scope: Scope,
    records: Mapping[str, DataType],
    type_graph: TypeGraph | None = None,
) -> Variable | None:
    """Resolve a (possibly dotted, possibly :Old/:New) reference to its Variable.

    Returns ``None`` when the reference cannot be resolved to a known variable
    or record field, for example a submodule instance name or an undeclared
    symbol. In that case no rules apply.
    """
    chain = resolve_var_chain(ref, scope, records, type_graph)
    return chain[-1] if chain else None


def is_const_reference(
    ref: VarRef,
    scope: Scope,
    records: Mapping[str, DataType],
    type_graph: TypeGraph | None = None,
) -> bool:
    """True when any segment of a resolved reference is declared ``Const``."""
    return any(variable.const for variable in resolve_var_chain(ref, scope, records, type_graph))
