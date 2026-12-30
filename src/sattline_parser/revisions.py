"""Declaration revision facts derived from datecodes and source ranges.

The datecode on a declaration is its version token. A revision fact pairs the
parser-owned declaration identity with the written datecode, its effective
comparison value, explicit presence and conflict state, and the declaration's
source range and end position. No per-declaration content hash is computed.

Facts are derived on demand from a parsed :class:`BasePicture` and the exact
source text that produced it. They are not stored on AST nodes and do not
change semantic fingerprints. Missing or out-of-range spans mark a fact
incomplete, and duplicate or conflicting declarations invalidate trust for
every member of the affected group. Consumers compare matched declarations by
identity with :func:`compare_declaration_revisions` and fall back to their
normal semantic path for every ``FALLBACK`` result.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from types import MappingProxyType

from .models import ast_model as m
from .models.datecode import effective_datecode
from .names import fold_identifier

__all__ = [
    "DatecodeConflictState",
    "DatecodePresence",
    "DeclarationKind",
    "DeclarationRevision",
    "DeclarationRevisionIdentity",
    "DeclarationRevisionInventory",
    "RevisionComparison",
    "RevisionComparisonStatus",
    "RevisionFallbackReason",
    "RevisionUnitContext",
    "UnitKind",
    "compare_declaration_revisions",
    "datecode_conflict_message",
    "datecode_version_groups",
    "declaration_group_key",
    "declaration_revisions",
]

#: One line break: CRLF, LF, or a lone CR, matching the source line rule.
_LINE_BREAK_RE = re.compile(r"\r\n|\r|\n")

#: A folded grouping key for one declaration occurrence.
GroupKey = tuple[object, ...]


def next_qualified_path(
    parent_qualified_path_key: tuple[tuple[str, int], ...],
    folded_segment: str,
    sibling_occurrences: dict[str, int],
) -> tuple[tuple[str, int], ...]:
    occurrence_index = sibling_occurrences.get(folded_segment, 0)
    sibling_occurrences[folded_segment] = occurrence_index + 1
    return (*parent_qualified_path_key, (folded_segment, occurrence_index))


class DeclarationKind(StrEnum):
    """The closed declaration kinds carried by revision facts."""

    BASE_PICTURE = "base-picture"
    MODULE = "module"
    FRAME_MODULE = "frame-module"
    MODULE_TYPE = "module-type"
    RECORD = "record"
    MODULE_INSTANCE = "module-instance"


class UnitKind(StrEnum):
    """Whether a unit is a program, a library, or not classified."""

    PROGRAM = "program"
    LIBRARY = "library"
    UNKNOWN = "unknown"


class DatecodePresence(StrEnum):
    """Whether a declaration carries a written datecode slot value."""

    PRESENT = "present"
    ABSENT = "absent"
    NOT_APPLICABLE = "not-applicable"


class DatecodeConflictState(StrEnum):
    """Whether one declaration belongs to a conflicting datecode group."""

    NONE = "none"
    CONFLICT = "conflict"


class RevisionComparisonStatus(StrEnum):
    """The result of comparing two matched declaration revisions."""

    UNCHANGED = "unchanged"
    CHANGED = "changed"
    FALLBACK = "fallback"


class RevisionFallbackReason(StrEnum):
    """Why a revision comparison fell back to the normal semantic path."""

    IDENTITY_MISMATCH = "identity-mismatch"
    ABSENT_DATECODE = "absent-datecode"
    DATECODE_NOT_APPLICABLE = "datecode-not-applicable"
    CONFLICT = "conflict"
    DUPLICATE = "duplicate"
    INCOMPLETE_SOURCE_RANGE = "incomplete-source-range"


@dataclass(frozen=True, slots=True)
class RevisionUnitContext:
    """The owning unit, library, file, and source context of one inventory.

    ``owner_key`` and ``library_key`` are folded identity keys; the matching
    ``*_spelling`` fields retain the written display spelling. ``source_key``
    is the library-qualified source label from the project ownership helpers.
    """

    owner_key: str = ""
    owner_spelling: str = ""
    library_key: str | None = None
    library_spelling: str | None = None
    file_name: str | None = None
    source_key: str = ""
    unit_kind: UnitKind = UnitKind.UNKNOWN

    def __post_init__(self) -> None:
        object.__setattr__(self, "owner_key", fold_identifier(self.owner_key))
        if self.library_key is not None:
            object.__setattr__(self, "library_key", fold_identifier(self.library_key))


@dataclass(frozen=True, slots=True)
class DeclarationRevisionIdentity:
    """The cross-version matching identity of one declaration.

    The identity key is ``(owner_key, library_key, unit_kind, kind,
    qualified_path_key)`` followed by ``instance_type_key`` only for module
    type instance nodes. ``path_key`` retains the folded names for display and
    ``qualified_path_key`` adds each name's occurrence index within its parent
    scope. Every key component is folded with
    :func:`~sattline_parser.names.fold_identifier`; the matching spelling
    fields retain the written names and paths separately.
    """

    owner_key: str
    library_key: str | None
    unit_kind: UnitKind
    kind: DeclarationKind
    path_key: tuple[str, ...]
    qualified_path_key: tuple[tuple[str, int], ...]
    instance_type_key: str | None = None
    owner_spelling: str = field(default="", compare=False)
    library_spelling: str | None = field(default=None, compare=False)
    path_spelling: tuple[str, ...] = field(default=(), compare=False)
    instance_type_spelling: str | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "owner_key", fold_identifier(self.owner_key))
        if self.library_key is not None:
            object.__setattr__(self, "library_key", fold_identifier(self.library_key))
        object.__setattr__(self, "path_key", tuple(fold_identifier(segment) for segment in self.path_key))
        object.__setattr__(
            self,
            "qualified_path_key",
            tuple((fold_identifier(segment), occurrence) for segment, occurrence in self.qualified_path_key),
        )
        if self.instance_type_key is not None:
            object.__setattr__(self, "instance_type_key", fold_identifier(self.instance_type_key))

    @property
    def key(self) -> tuple[object, ...]:
        """The matching key, with the instance type segment only when applicable."""
        parts: tuple[object, ...] = (
            self.owner_key,
            self.library_key,
            self.unit_kind,
            self.kind,
            self.qualified_path_key,
        )
        if self.instance_type_key is not None:
            return (*parts, self.instance_type_key)
        return parts


@dataclass(frozen=True, slots=True)
class DeclarationRevision:
    """One declaration's revision facts inside a unit inventory."""

    identity: DeclarationRevisionIdentity
    kind: DeclarationKind
    name: str
    display_path: str
    module_path: str
    context: RevisionUnitContext
    moduletype_name: str | None
    full_range: m.SourceSpan | None
    end_line: int | None
    end_column: int | None
    datecode: int | None
    effective_datecode: int | None
    datecode_presence: DatecodePresence
    datecode_conflict: DatecodeConflictState
    duplicate: bool
    occurrence_index: int
    occurrence_count: int
    range_complete: bool

    @property
    def identity_key(self) -> tuple[object, ...]:
        """The folded matching key of this declaration."""
        return self.identity.key

    @property
    def owner_key(self) -> str:
        return self.context.owner_key

    @property
    def owner_spelling(self) -> str:
        return self.context.owner_spelling

    @property
    def library_key(self) -> str | None:
        return self.context.library_key

    @property
    def library_spelling(self) -> str | None:
        return self.context.library_spelling

    @property
    def file_name(self) -> str | None:
        return self.context.file_name

    @property
    def source_key(self) -> str:
        return self.context.source_key

    @property
    def unit_kind(self) -> UnitKind:
        return self.context.unit_kind

    @property
    def complete(self) -> bool:
        """Whether the declaration has a valid in-bounds source range."""
        return self.range_complete and self.end_line is not None and self.end_column is not None

    @property
    def trusted_for_reuse(self) -> bool:
        """Whether datecode trust holds for this declaration on its own."""
        return (
            self.complete
            and not self.duplicate
            and self.datecode_conflict is DatecodeConflictState.NONE
            and self.datecode_presence is DatecodePresence.PRESENT
            and self.effective_datecode is not None
        )


@dataclass(frozen=True, slots=True)
class DeclarationRevisionInventory:
    """Every declaration revision of one unit, in source and section order."""

    context: RevisionUnitContext
    revisions: tuple[DeclarationRevision, ...]

    @property
    def by_identity_key(self) -> Mapping[tuple[object, ...], DeclarationRevision]:
        """Revisions keyed by qualified identity; exact duplicates keep the first one."""
        first: dict[tuple[object, ...], DeclarationRevision] = {}
        for revision in self.revisions:
            first.setdefault(revision.identity_key, revision)
        return MappingProxyType(first)

    @property
    def complete(self) -> bool:
        """Whether every revision has a complete in-bounds source range."""
        return all(revision.complete for revision in self.revisions)

    @property
    def conflicts(self) -> tuple[DeclarationRevision, ...]:
        """Every revision belonging to a conflicting datecode group."""
        return tuple(
            revision for revision in self.revisions if revision.datecode_conflict is DatecodeConflictState.CONFLICT
        )

    @property
    def duplicates(self) -> tuple[DeclarationRevision, ...]:
        """Every revision belonging to a duplicate declaration group."""
        return tuple(revision for revision in self.revisions if revision.duplicate)


@dataclass(frozen=True, slots=True)
class RevisionComparison:
    """The comparison of two matched declaration revisions."""

    status: RevisionComparisonStatus
    reason: RevisionFallbackReason | None = None
    before: DeclarationRevision | None = None
    after: DeclarationRevision | None = None

    @property
    def fallback(self) -> bool:
        return self.status is RevisionComparisonStatus.FALLBACK

    @property
    def unchanged(self) -> bool:
        return self.status is RevisionComparisonStatus.UNCHANGED

    @property
    def changed(self) -> bool:
        return self.status is RevisionComparisonStatus.CHANGED


def declaration_group_key(
    *,
    owner_key: str,
    library_key: str | None,
    unit_kind: UnitKind,
    kind: DeclarationKind,
    name: str,
    qualified_path_key: Sequence[tuple[str, int]] = (),
    instance_type_key: str | None = None,
) -> GroupKey:
    """The within-unit grouping key for duplicate and conflict detection.

    Records and module types group unit-wide by folded name. Modules, frame
    modules, and module type instances group by their full qualified path and
    folded name, including each segment's occurrence index, so repeated sibling
    occurrences have distinct revision identities. Language validation owns any rule that
    forbids a repeated sibling name. Module type instances add their folded
    module type name. A base picture groups by its owner context.
    """
    folded_owner = fold_identifier(owner_key)
    folded_library = None if library_key is None else fold_identifier(library_key)
    if kind is DeclarationKind.BASE_PICTURE:
        return (folded_owner, folded_library, unit_kind, kind)
    folded_name = fold_identifier(name)
    if kind in (DeclarationKind.RECORD, DeclarationKind.MODULE_TYPE):
        return (folded_owner, folded_library, unit_kind, kind, folded_name)
    folded_qualified_path = tuple((fold_identifier(segment), occurrence) for segment, occurrence in qualified_path_key)
    if kind is DeclarationKind.MODULE_INSTANCE:
        folded_instance = None if instance_type_key is None else fold_identifier(instance_type_key)
        return (folded_owner, folded_library, unit_kind, kind, folded_qualified_path, folded_name, folded_instance)
    return (folded_owner, folded_library, unit_kind, kind, folded_qualified_path, folded_name)


def datecode_version_groups(
    entries: Iterable[tuple[GroupKey, int | None, str | None]],
    *,
    effective: Callable[[int | None], int | None] = effective_datecode,
) -> dict[GroupKey, dict[int, set[str]]]:
    """Group effective datecode versions and their source labels by group key.

    ``entries`` carries ``(group_key, written datecode, label)`` values. A
    missing datecode contributes no version. A group with two or more distinct
    versions is a datecode conflict.
    """
    groups: dict[GroupKey, dict[int, set[str]]] = {}
    for key, datecode, label in entries:
        version = effective(datecode)
        if version is None:
            continue
        labels = groups.setdefault(key, {}).setdefault(version, set())
        if label is not None:
            labels.add(label)
    return groups


def datecode_conflict_message(
    kind: str,
    name: str,
    datecode: int | None,
    known: Mapping[int, Iterable[str]] | None,
    *,
    source_label: str,
    effective: int | None,
) -> str | None:
    """The shared conflict sentence for one declaration, or ``None``.

    The caller computes the effective value so a validation seam can retain
    its own reduction hook. The message preserves the written datecode and
    includes the effective value in parentheses when they differ.
    """
    if datecode is None or not known or effective is None:
        return None
    others = {version: labels for version, labels in known.items() if version != effective}
    if not others:
        return None
    detail = ", ".join(f"{version} in {', '.join(sorted(labels))}" for version, labels in sorted(others.items()))
    shown = str(datecode) if datecode == effective else f"{datecode} (effective {effective})"
    return f"{kind} {name!r} datecode {shown} in {source_label} conflicts with {detail}"


def compare_declaration_revisions(
    before: DeclarationRevision,
    after: DeclarationRevision,
) -> RevisionComparison:
    """Compare two matched declarations using their revision facts.

    Equal effective datecodes on complete, present, conflict-free, non-duplicate
    declarations prove ``UNCHANGED``. Different datecodes produce ``CHANGED``
    so the consumer takes its normal semantic path. Every unproven case returns
    ``FALLBACK`` with an explicit reason.
    """
    if before.identity_key != after.identity_key:
        return RevisionComparison(
            RevisionComparisonStatus.FALLBACK,
            RevisionFallbackReason.IDENTITY_MISMATCH,
            before,
            after,
        )
    if before.datecode_presence is DatecodePresence.ABSENT or after.datecode_presence is DatecodePresence.ABSENT:
        return RevisionComparison(
            RevisionComparisonStatus.FALLBACK,
            RevisionFallbackReason.ABSENT_DATECODE,
            before,
            after,
        )
    if (
        before.datecode_presence is DatecodePresence.NOT_APPLICABLE
        or after.datecode_presence is DatecodePresence.NOT_APPLICABLE
    ):
        return RevisionComparison(
            RevisionComparisonStatus.FALLBACK,
            RevisionFallbackReason.DATECODE_NOT_APPLICABLE,
            before,
            after,
        )
    if (
        before.datecode_conflict is DatecodeConflictState.CONFLICT
        or after.datecode_conflict is DatecodeConflictState.CONFLICT
    ):
        return RevisionComparison(
            RevisionComparisonStatus.FALLBACK,
            RevisionFallbackReason.CONFLICT,
            before,
            after,
        )
    if before.duplicate or after.duplicate:
        return RevisionComparison(
            RevisionComparisonStatus.FALLBACK,
            RevisionFallbackReason.DUPLICATE,
            before,
            after,
        )
    if not before.complete or not after.complete:
        return RevisionComparison(
            RevisionComparisonStatus.FALLBACK,
            RevisionFallbackReason.INCOMPLETE_SOURCE_RANGE,
            before,
            after,
        )
    if before.effective_datecode is None or after.effective_datecode is None:
        return RevisionComparison(
            RevisionComparisonStatus.FALLBACK,
            RevisionFallbackReason.ABSENT_DATECODE,
            before,
            after,
        )
    if before.effective_datecode == after.effective_datecode:
        return RevisionComparison(RevisionComparisonStatus.UNCHANGED, before=before, after=after)
    return RevisionComparison(RevisionComparisonStatus.CHANGED, before=before, after=after)


@dataclass(frozen=True, slots=True)
class _DeclarationNode:
    kind: DeclarationKind
    name: str
    path_segment: str
    moduletype_name: str | None
    span: m.SourceSpan | None
    datecode: int | None
    datecode_presence: DatecodePresence


def _line_starts(source_text: str) -> tuple[int, ...]:
    starts = [0]
    for match in _LINE_BREAK_RE.finditer(source_text):
        starts.append(match.end())
    return tuple(starts)


def _end_position(starts: tuple[int, ...], offset: int) -> tuple[int, int]:
    line_index = bisect_right(starts, offset) - 1
    line_start = starts[line_index]
    return line_index + 1, offset - line_start + 1


def _presence(datecode: int | None) -> DatecodePresence:
    return DatecodePresence.PRESENT if datecode is not None else DatecodePresence.ABSENT


def _node_declaration(node: object) -> _DeclarationNode:
    if isinstance(node, m.BasePicture):
        return _DeclarationNode(
            DeclarationKind.BASE_PICTURE,
            node.name,
            "",
            None,
            node.full_range,
            node.datecode,
            _presence(node.datecode),
        )
    if isinstance(node, m.DataType):
        return _DeclarationNode(
            DeclarationKind.RECORD,
            node.name,
            f"TypeDef:{node.name}",
            None,
            node.declaration_span,
            node.datecode,
            _presence(node.datecode),
        )
    if isinstance(node, m.ModuleTypeDef):
        return _DeclarationNode(
            DeclarationKind.MODULE_TYPE,
            node.name,
            f"TypeDef:{node.name}",
            None,
            node.declaration_span,
            node.datecode,
            _presence(node.datecode),
        )
    if isinstance(node, m.SingleModule):
        return _DeclarationNode(
            DeclarationKind.MODULE,
            node.header.name,
            node.header.name,
            None,
            node.full_range,
            node.datecode,
            _presence(node.datecode),
        )
    if isinstance(node, m.FrameModule):
        return _DeclarationNode(
            DeclarationKind.FRAME_MODULE,
            node.header.name,
            node.header.name,
            None,
            node.full_range,
            node.datecode,
            _presence(node.datecode),
        )
    if isinstance(node, m.ModuleTypeInstance):
        return _DeclarationNode(
            DeclarationKind.MODULE_INSTANCE,
            node.header.name,
            node.header.name,
            node.moduletype_name,
            node.full_range,
            None,
            DatecodePresence.NOT_APPLICABLE,
        )
    raise TypeError(f"not a declaration node: {type(node).__name__}")


type _ChildDeclaration = m.DataType | m.ModuleTypeDef | m.SingleModule | m.FrameModule | m.ModuleTypeInstance


def _container_children(
    container: m.BasePicture | m.SingleModule | m.FrameModule | m.ModuleTypeDef,
) -> list[_ChildDeclaration]:
    if container.sections:
        children: list[_ChildDeclaration] = []
        for section in container.sections:
            if section.kind == "definitions":
                children.extend(section.declarations)
            elif section.kind == "submodules":
                children.extend(section.submodules)
        return children
    if isinstance(container, m.BasePicture):
        return [*container.datatype_defs, *container.moduletype_defs, *container.submodules]
    return list(container.submodules)


def _walk_declaration(
    node: object,
    parent_path_key: tuple[str, ...],
    parent_path_spelling: tuple[str, ...],
    parent_qualified_path_key: tuple[tuple[str, int], ...],
    sibling_occurrences: dict[str, int],
) -> Iterable[tuple[_DeclarationNode, tuple[str, ...], tuple[str, ...], tuple[tuple[str, int], ...]]]:
    declaration = _node_declaration(node)
    if isinstance(node, m.BasePicture):
        path_key: tuple[str, ...] = ()
        path_spelling: tuple[str, ...] = ()
        qualified_path_key: tuple[tuple[str, int], ...] = ()
    else:
        folded_segment = fold_identifier(declaration.path_segment)
        path_key = (*parent_path_key, folded_segment)
        path_spelling = (*parent_path_spelling, declaration.path_segment)
        qualified_path_key = next_qualified_path(parent_qualified_path_key, folded_segment, sibling_occurrences)
    yield declaration, path_key, path_spelling, qualified_path_key
    if isinstance(node, (m.BasePicture, m.SingleModule, m.FrameModule, m.ModuleTypeDef)):
        child_occurrences: dict[str, int] = {}
        for child in _container_children(node):
            yield from _walk_declaration(
                child,
                path_key,
                path_spelling,
                qualified_path_key,
                child_occurrences,
            )


def _range_facts(
    span: m.SourceSpan | None,
    source_length: int,
    starts: tuple[int, ...],
) -> tuple[int | None, int | None, bool]:
    if span is None:
        return None, None, False
    if span.line < 1 or span.column < 1 or span.start < 0 or span.end <= span.start or span.end > source_length:
        return None, None, False
    end_line, end_column = _end_position(starts, span.end)
    return end_line, end_column, True


def declaration_revisions(
    picture: m.BasePicture,
    source_text: str,
    *,
    context: RevisionUnitContext | None = None,
) -> DeclarationRevisionInventory:
    """Derive declaration revision facts from *picture* and *source_text*.

    All declaration kinds are walked in source and section order, including
    nested declarations and module type instances. Ranges use ``full_range`` on
    ``BasePicture``, ``SingleModule``, ``FrameModule``, and
    ``ModuleTypeInstance``, and ``declaration_span`` on ``DataType`` and
    ``ModuleTypeDef``. Missing or invalid ranges remain explicit incomplete
    facts. The supplied *context* labels owner, library, unit, and source; it
    does not prove the source text belongs to the AST. Use the project helper
    for source-proof pairing.
    """
    unit_context = RevisionUnitContext() if context is None else context
    starts = _line_starts(source_text)
    source_length = len(source_text)
    entries: list[tuple[DeclarationRevision, GroupKey]] = []

    for declaration, path_key, path_spelling, qualified_path_key in _walk_declaration(picture, (), (), (), {}):
        instance_type_spelling = declaration.moduletype_name
        instance_type_key = None if instance_type_spelling is None else fold_identifier(instance_type_spelling)
        identity = DeclarationRevisionIdentity(
            owner_key=unit_context.owner_key,
            library_key=unit_context.library_key,
            unit_kind=unit_context.unit_kind,
            kind=declaration.kind,
            path_key=path_key,
            qualified_path_key=qualified_path_key,
            instance_type_key=instance_type_key,
            owner_spelling=unit_context.owner_spelling,
            library_spelling=unit_context.library_spelling,
            path_spelling=path_spelling,
            instance_type_spelling=instance_type_spelling,
        )
        group_key = declaration_group_key(
            owner_key=unit_context.owner_key,
            library_key=unit_context.library_key,
            unit_kind=unit_context.unit_kind,
            kind=declaration.kind,
            name=declaration.name,
            qualified_path_key=qualified_path_key,
            instance_type_key=instance_type_spelling,
        )
        end_line, end_column, range_complete = _range_facts(declaration.span, source_length, starts)
        effective = None if declaration.datecode is None else effective_datecode(declaration.datecode)
        display_path = ".".join(path_spelling) if path_spelling else declaration.name
        module_path = "/".join(path_spelling)
        revision = DeclarationRevision(
            identity=identity,
            kind=declaration.kind,
            name=declaration.name,
            display_path=display_path,
            module_path=module_path,
            context=unit_context,
            moduletype_name=declaration.moduletype_name,
            full_range=declaration.span,
            end_line=end_line,
            end_column=end_column,
            datecode=declaration.datecode,
            effective_datecode=effective,
            datecode_presence=declaration.datecode_presence,
            datecode_conflict=DatecodeConflictState.NONE,
            duplicate=False,
            occurrence_index=0,
            occurrence_count=1,
            range_complete=range_complete,
        )
        entries.append((revision, group_key))

    positions: dict[GroupKey, int] = {}
    totals: dict[GroupKey, int] = {}
    for _revision, group_key in entries:
        totals[group_key] = totals.get(group_key, 0) + 1
    conflict_groups = datecode_version_groups(
        ((group_key, revision.datecode, None) for revision, group_key in entries),
        effective=effective_datecode,
    )
    conflict_keys = {group_key for group_key, versions in conflict_groups.items() if len(versions) > 1}
    revisions: list[DeclarationRevision] = []
    for revision, group_key in entries:
        occurrence_index = positions.get(group_key, 0)
        positions[group_key] = occurrence_index + 1
        occurrence_count = totals[group_key]
        revisions.append(
            replace(
                revision,
                occurrence_index=occurrence_index,
                occurrence_count=occurrence_count,
                duplicate=occurrence_count > 1,
                datecode_conflict=(
                    DatecodeConflictState.CONFLICT if group_key in conflict_keys else DatecodeConflictState.NONE
                ),
            )
        )
    return DeclarationRevisionInventory(context=unit_context, revisions=tuple(revisions))
