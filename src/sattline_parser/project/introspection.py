"""Immutable value types for the resolved project index.

The index exposes three fact families: declarations (:class:`ResolvedDefinition`),
name references (:class:`ResolvedReference`), and calls (:class:`ResolvedCall`).
A definition has a stable declaration key; a reference names either the key it
resolved to or a typed unresolved reason; a call carries the selected target and
its argument facts. Module traversal uses :class:`ModuleTree` and
:class:`ModuleNode`, where runtime instance and navigation segments are distinct
from declaration nodes.

The types are pure values with no loading or query logic. The builder lives in
:mod:`sattline_parser.project.index`.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum

from sattline_parser.builtins.functions import BuiltinFunction
from sattline_parser.models._ast_model_support import InitValue
from sattline_parser.models.ast_model import SourceSpan

from .resolution import DefinitionNamespace

__all__ = [
    "AccessMode",
    "AccessRole",
    "ArgumentKind",
    "CallArgumentFact",
    "CallKind",
    "IndexFamily",
    "ModuleNode",
    "ModuleNodeKind",
    "ModuleTree",
    "OrderedMergeEntry",
    "OrderedMergeView",
    "ReferenceOrigin",
    "ResolvedAccess",
    "ResolvedCall",
    "ResolvedDefinition",
    "ResolvedReference",
    "SymbolKind",
    "UnresolvedReason",
]


class SymbolKind(StrEnum):
    """The kind of declaration or reference one resolved fact records."""

    PROGRAM = "program"
    DATATYPE = "datatype"
    MODULETYPE = "moduletype"
    PARAMETER = "parameter"
    VARIABLE = "variable"
    FIELD = "field"


class UnresolvedReason(StrEnum):
    """Why a reference or call has no selected target.

    Ordered lookup never produces ambiguity. ``NO_SELECTED_OWNER`` means no
    visible declaration supplied a target, ``PRIVATE_DEFINITION`` means the
    first ordered match is private to another unit, ``UNKNOWN_FIELD`` and
    ``UNKNOWN_DATATYPE`` mean a record path could not be followed, and
    ``UNKNOWN_RULE`` means the call name has no known builtin rule.
    """

    NO_SELECTED_OWNER = "no-selected-owner"
    PRIVATE_DEFINITION = "private-definition"
    UNKNOWN_FIELD = "unknown-field"
    UNKNOWN_DATATYPE = "unknown-datatype"
    UNKNOWN_RULE = "unknown-rule"
    MODULE_TYPE_CYCLE = "module-type-cycle"


class ReferenceOrigin(StrEnum):
    """Which companion or source file a reference came from."""

    SOURCE = "source"
    GRAPHICS = "graphics"


class IndexFamily(StrEnum):
    """One lazily built family of resolved project index facts."""

    DEFINITIONS = "definitions"
    REFERENCES = "references"
    CALLS = "calls"
    MODULE_TREES = "module-trees"
    ACCESSES = "accesses"
    STORAGE = "storage"
    SEMANTIC_FACTS = "semantic-facts"
    INSTANTIATION = "instantiation"
    PARAMETER_BINDINGS = "parameter-bindings"


class AccessRole(StrEnum):
    """The resolved read or write role of one reference occurrence."""

    READ = "read"
    WRITE = "write"
    READ_WRITE = "read-write"
    OUTPUT_ARGUMENT = "output-argument"
    MAPPING_TARGET = "mapping-target"
    MAPPING_SOURCE = "mapping-source"
    STATE_READ = "state-read"
    GRAPHICS_REFERENCE = "graphics-reference"


class AccessMode(StrEnum):
    """The data direction of one resolved access."""

    READ = "read"
    WRITE = "write"
    READ_WRITE = "read-write"


class CallKind(StrEnum):
    """The selected callable category."""

    FUNCTION = "function"
    PROCEDURE = "procedure"
    UNKNOWN = "unknown"


class ArgumentKind(StrEnum):
    """The syntactic form of one call argument."""

    LITERAL = "literal"
    VARIABLE = "variable"
    EXPRESSION = "expression"


class ModuleNodeKind(StrEnum):
    """The structural role of one node in a unit's module tree."""

    ROOT = "root"
    MODULE = "module"
    FRAME = "frame"
    MODULE_TYPE = "moduletype"
    RECORD = "record"
    INSTANCE = "instance"
    DEFINITION = "definition"


@dataclass(frozen=True, slots=True)
class ResolvedDefinition:
    """One declaration in the resolved project index.

    ``key`` is stable across rebuilds and combines the owning unit, namespace,
    declaration identity, and path. ``program`` is the unit display name and
    ``owner`` its language identity key. ``datatype`` is the effective
    datatype text when the declaration has one. ``module_path`` is the full
    module tree path including synthetic ``TypeDef:<name>`` segments,
    ``field_path`` is the segment path below a record definition, and
    ``display_path`` joins them into one readable path.
    """

    key: str
    owner: str
    program: str
    namespace: DefinitionNamespace
    name: str
    kind: SymbolKind
    datatype: str | None
    module_path: tuple[str, ...]
    display_path: str
    field_path: tuple[str, ...]
    file: str | None
    library: str | None
    source: str
    span: SourceSpan | None
    initializer: InitValue | None
    modifiers: tuple[str, ...]

    @property
    def offset(self) -> int:
        """The source offset of the declaration span, or ``-1`` when absent."""
        return -1 if self.span is None else self.span.start


@dataclass(frozen=True, slots=True)
class ResolvedReference:
    """One name reference and the declaration key it selected.

    The source identity names the file the reference appeared in, using the
    library-qualified file key when a library is known. ``line``, ``column``,
    and ``length`` are original-source coordinates. ``text`` is the spelling
    written at the site and ``state`` is the optional ``old``/``new`` suffix.
    Exactly one of ``target_key`` and ``unresolved_reason`` is set.
    """

    owner: str
    program: str
    source: str
    file: str | None
    library: str | None
    kind: SymbolKind
    text: str
    state: str | None
    line: int
    column: int
    length: int
    module_path: tuple[str, ...]
    span: SourceSpan | None
    target_key: str | None
    unresolved_reason: UnresolvedReason | None
    origin: ReferenceOrigin = ReferenceOrigin.SOURCE
    access_role: AccessRole = AccessRole.READ
    access_mode: AccessMode | None = None

    @property
    def role(self) -> AccessRole:
        """The resolved access role, defaulting to a plain read."""
        return self.access_role

    @property
    def mode(self) -> AccessMode:
        """The access direction implied by the role and explicit mode."""
        if self.access_mode is not None:
            return self.access_mode
        if self.access_role in {AccessRole.WRITE, AccessRole.MAPPING_TARGET}:
            return AccessMode.WRITE
        if self.access_role is AccessRole.READ_WRITE:
            return AccessMode.READ_WRITE
        if self.access_role is AccessRole.OUTPUT_ARGUMENT:
            return AccessMode.WRITE
        return AccessMode.READ

    @property
    def name(self) -> str:
        """The written reference text, matching the historical usage field."""
        return self.text

    @property
    def module_context(self) -> str:
        """The reference's module path joined for display."""
        return ".".join(self.module_path)

    @property
    def offset(self) -> int:
        """The source offset of the reference span, or ``-1`` when absent."""
        return -1 if self.span is None else self.span.start

    @property
    def resolved(self) -> bool:
        """Whether a declaration key was selected."""
        return self.target_key is not None


@dataclass(frozen=True, slots=True)
class ResolvedAccess:
    """One resolved reference with its read, write, or mapping role."""

    owner: str
    program: str
    source: str
    file: str | None
    library: str | None
    module_path: tuple[str, ...]
    kind: SymbolKind
    text: str
    state: str | None
    role: AccessRole
    mode: AccessMode
    line: int
    column: int
    length: int
    span: SourceSpan | None
    target_key: str | None
    unresolved_reason: UnresolvedReason | None
    origin: ReferenceOrigin = ReferenceOrigin.SOURCE

    @property
    def name(self) -> str:
        """The written reference text, matching the reference query field."""
        return self.text

    @property
    def module_context(self) -> str:
        """The access's module path joined for display."""
        return ".".join(self.module_path)

    @property
    def offset(self) -> int:
        """The source offset of the access span, or ``-1`` when absent."""
        return -1 if self.span is None else self.span.start

    @property
    def resolved(self) -> bool:
        """Whether a declaration key was selected."""
        return self.target_key is not None

    @property
    def access_role(self) -> AccessRole:
        """Alias for :attr:`role`."""
        return self.role


@dataclass(frozen=True, slots=True)
class CallArgumentFact:
    """One argument fact of a resolved call."""

    position: int
    kind: ArgumentKind
    datatype: str | None
    direction: str | None
    literal: InitValue | None
    reference_key: str | None
    text: str | None
    span: SourceSpan | None


@dataclass(frozen=True, slots=True)
class ResolvedCall:
    """One call site with its selected target, signature, and arguments.

    ``target`` is the canonical selected target name when a builtin signature
    was selected, otherwise ``None``. ``signature`` is that resolved builtin
    signature. ``call_kind`` is the selected function or procedure category, or
    ``UNKNOWN`` when ``unresolved_reason`` is ``UNKNOWN_RULE``.
    """

    owner: str
    program: str
    source: str
    file: str | None
    library: str | None
    name: str
    target: str | None
    signature: BuiltinFunction | None
    call_kind: CallKind
    line: int
    column: int
    length: int
    module_path: tuple[str, ...]
    span: SourceSpan | None
    argument_facts: tuple[CallArgumentFact, ...]
    unresolved_reason: UnresolvedReason | None
    origin: ReferenceOrigin = ReferenceOrigin.SOURCE
    #: Concrete module invocation path when this call came from an expanded
    #: module-type instance; empty for an ordinary source call site.
    instance_path: tuple[str, ...] = ()

    @property
    def selected_target(self) -> str | None:
        """The selected target name, or ``None`` when unresolved."""
        return self.target

    @property
    def module_context(self) -> str:
        """The call's module path joined for display."""
        return ".".join(self.module_path)

    @property
    def offset(self) -> int:
        """The source offset of the call span, or ``-1`` when absent."""
        return -1 if self.span is None else self.span.start

    @property
    def instance_display_path(self) -> str:
        """The concrete invocation path joined for display, or ``""``."""
        return ".".join(self.instance_path)


@dataclass(frozen=True, slots=True)
class OrderedMergeEntry:
    """One definition in an ordered merge view with its selection state."""

    definition: ResolvedDefinition
    owner: str
    selected: bool
    shadowed_by: str | None


@dataclass(frozen=True, slots=True)
class OrderedMergeView:
    """Definitions visible to a target owner in resolution precedence order.

    Entries list the target unit's own definitions first, then record and
    module-type definitions from each effective dependency in lookup order.
    A later declaration of the same namespace and folded name is retained with
    ``selected=False`` and names the winning declaration in ``shadowed_by``.
    """

    target: str
    owners: tuple[str, ...]
    entries: tuple[OrderedMergeEntry, ...]

    @property
    def selected(self) -> tuple[ResolvedDefinition, ...]:
        """The winning definitions in merge order."""
        return tuple(entry.definition for entry in self.entries if entry.selected)

    @property
    def definitions(self) -> tuple[ResolvedDefinition, ...]:
        """Every merged definition in precedence order, including shadowed ones."""
        return tuple(entry.definition for entry in self.entries)


@dataclass(frozen=True, slots=True)
class ModuleNode:
    """One node in a unit's module tree.

    ``path`` is the full path from the unit root, with synthetic
    ``TypeDef:<name>`` segments for record and module-type definitions.
    ``origin`` is the library-qualified source key of the file that declared
    the node. ``definition_key`` links declaration nodes to the resolved index
    and ``target_key`` links an instance node to its selected module type.
    """

    kind: ModuleNodeKind
    name: str
    path: tuple[str, ...]
    owner: str
    origin: str
    definition_key: str | None = None
    target_key: str | None = None
    children: tuple[ModuleNode, ...] = ()

    @property
    def display_path(self) -> str:
        """The full path joined for display."""
        return ".".join(self.path)


@dataclass(frozen=True, slots=True)
class ModuleTree:
    """A unit module tree plus its flattened pre-order node tuple."""

    root: ModuleNode
    nodes: tuple[ModuleNode, ...]

    def __iter__(self) -> Iterator[ModuleNode]:
        """Iterate every node in pre-order."""
        return iter(self.nodes)

    def __len__(self) -> int:
        """Number of nodes in the tree."""
        return len(self.nodes)
