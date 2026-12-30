"""Adapters from a loaded SattLineProject to snapshot key inputs.

This module builds the pure snapshot key models defined in
:mod:`sattline_parser.project.snapshot_keys` from a loaded
:class:`~sattline_parser.project.project.SattLineProject`. Every unit and
definition input uses its canonical folded language identity after alias
resolution; filesystem identities, view keys, and display spellings never
enter a digest.

Missing source proof fails closed with
:class:`~sattline_parser.project.session.StaleProjectError` rather than
silently producing an empty proof. Unavailable data stays explicit
``UNKNOWN``; ``NOT_APPLICABLE`` is used only where the language genuinely has
no marker (records, modules, frame modules, base pictures, and module type
instances carry no privacy marker; only module type definitions do). No formal
direction, type owner, privacy, trust, or ambiguity is ever invented.
``TRUSTED`` requires both revision checks (complete range, present datecode,
no conflict, no duplicate) and contract checks (privacy established, every
field and formal type owner established) to pass.

The public surface is one cohesive class, :class:`SnapshotAdapter`, that a
later loader integration can construct once per loaded project and call per
unit.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING

from sattline_parser.builtins.records import BUILTIN_RECORD_SPECS
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    FrameModule,
    ModuleTypeDef,
    ModuleTypeInstance,
    ScalarDatatype,
    SingleModule,
    Variable,
)
from sattline_parser.names import fold_identifier
from sattline_parser.revisions import (
    DatecodeConflictState,
    DatecodePresence,
    DeclarationKind,
    DeclarationRevision,
    DeclarationRevisionInventory,
    RevisionFallbackReason,
    UnitKind,
    next_qualified_path,
)
from sattline_parser.validation.typing import is_anytype_datatype

from .index import BUILTIN_DEFINITION_OWNER
from .introspection import OrderedMergeEntry, ResolvedDefinition
from .models import SattLineProgram
from .resolution import DefinitionNamespace, lookup_dependencies_from_programs
from .revisions import project_declaration_revisions
from .session import StaleProjectError
from .snapshot_keys import (
    DeclarationPrivacy,
    DeclarationSignature,
    DeclarationTrustState,
    DependencyEdgeSignature,
    ExportedDefinition,
    FieldSignature,
    FormalSignature,
    NameLookupEntry,
    NameLookupState,
    ReferencedBoundaryFingerprint,
    SidecarFingerprint,
    TypeOwnerState,
    UnitAnalysisKey,
    UnitSnapshotKey,
    compute_referenced_boundary_fingerprint,
    compute_sidecar_fingerprint,
    compute_unit_analysis_key,
    compute_unit_snapshot_key,
)
from .source_proof import SourceSnapshot

if TYPE_CHECKING:
    from .index import ProjectIndex
    from .project import SattLineProject

__all__ = ["SnapshotAdapter"]

#: Namespaces whose definitions a unit exports to its dependents.
_EXPORTED_NAMESPACES: frozenset[DefinitionNamespace] = frozenset(
    {DefinitionNamespace.DATATYPE, DefinitionNamespace.MODULETYPE}
)

#: Revision kinds that correspond to exported definitions.
_EXPORTED_KINDS: frozenset[DeclarationKind] = frozenset({DeclarationKind.RECORD, DeclarationKind.MODULE_TYPE})


def _path_segment_for(node: object) -> str:
    """The revision path segment for one declaration node."""
    if isinstance(node, (DataType, ModuleTypeDef)):
        return f"TypeDef:{node.name}"
    if isinstance(node, (SingleModule, FrameModule)):
        return node.header.name
    if isinstance(node, ModuleTypeInstance):
        return node.header.name
    return ""


def _kind_for(node: object) -> DeclarationKind | None:
    """The revision declaration kind for one AST node, or ``None``."""
    if isinstance(node, BasePicture):
        return DeclarationKind.BASE_PICTURE
    if isinstance(node, DataType):
        return DeclarationKind.RECORD
    if isinstance(node, ModuleTypeDef):
        return DeclarationKind.MODULE_TYPE
    if isinstance(node, SingleModule):
        return DeclarationKind.MODULE
    if isinstance(node, FrameModule):
        return DeclarationKind.FRAME_MODULE
    if isinstance(node, ModuleTypeInstance):
        return DeclarationKind.MODULE_INSTANCE
    return None


def _container_children(
    container: BasePicture | SingleModule | FrameModule | ModuleTypeDef,
) -> list[object]:
    """The declaration children of one module container, in source order."""
    if container.sections:
        children: list[object] = []
        for section in container.sections:
            if section.kind == "definitions":
                children.extend(section.declarations)
            elif section.kind == "submodules":
                children.extend(section.submodules)
        return children
    if isinstance(container, BasePicture):
        return [*container.datatype_defs, *container.moduletype_defs, *container.submodules]
    return list(container.submodules)


def _walk_declaration_paths(
    node: object,
    parent_path_key: tuple[str, ...],
    parent_qualified_path_key: tuple[tuple[str, int], ...],
    sibling_occurrences: dict[str, int],
) -> Iterator[tuple[DeclarationKind, tuple[str, ...], tuple[tuple[str, int], ...], object]]:
    """Yield display and qualified paths with each declaration node.

    The computation mirrors :func:`sattline_parser.revisions.declaration_revisions`
    so both path forms match the revision inventory for the same node.
    """
    kind = _kind_for(node)
    if kind is None:
        return
    if isinstance(node, BasePicture):
        path_key: tuple[str, ...] = ()
        qualified_path_key: tuple[tuple[str, int], ...] = ()
    else:
        folded_segment = fold_identifier(_path_segment_for(node))
        path_key = (*parent_path_key, folded_segment)
        qualified_path_key = next_qualified_path(parent_qualified_path_key, folded_segment, sibling_occurrences)
    yield kind, path_key, qualified_path_key, node
    if isinstance(node, (BasePicture, SingleModule, FrameModule, ModuleTypeDef)):
        child_occurrences: dict[str, int] = {}
        for child in _container_children(node):
            yield from _walk_declaration_paths(
                child,
                path_key,
                qualified_path_key,
                child_occurrences,
            )


def _fallback_reasons_for(revision: DeclarationRevision) -> tuple[RevisionFallbackReason, ...]:
    """The explicit revision fallback reasons for one declaration revision."""
    reasons: list[RevisionFallbackReason] = []
    if revision.datecode_presence is DatecodePresence.ABSENT:
        reasons.append(RevisionFallbackReason.ABSENT_DATECODE)
    elif revision.datecode_presence is DatecodePresence.NOT_APPLICABLE:
        reasons.append(RevisionFallbackReason.DATECODE_NOT_APPLICABLE)
    if revision.datecode_conflict is DatecodeConflictState.CONFLICT:
        reasons.append(RevisionFallbackReason.CONFLICT)
    if revision.duplicate:
        reasons.append(RevisionFallbackReason.DUPLICATE)
    if not revision.complete:
        reasons.append(RevisionFallbackReason.INCOMPLETE_SOURCE_RANGE)
    return tuple(reasons)


def _privacy_for(node: object) -> DeclarationPrivacy:
    """The established privacy of one declaration node.

    Only module type definitions carry a privacy marker in the language
    (``PRIVATE_``). Every other declaration kind genuinely has no privacy
    marker, so ``NOT_APPLICABLE`` is returned rather than ``UNKNOWN``.
    """
    if isinstance(node, ModuleTypeDef):
        return DeclarationPrivacy.PRIVATE if node.is_private else DeclarationPrivacy.PUBLIC
    return DeclarationPrivacy.NOT_APPLICABLE


def _variable_modifiers(variable: Variable) -> tuple[str, ...]:
    """The active modifiers of one variable in source order, deduplicated."""
    active: list[str] = []
    if variable.global_var:
        active.append("global")
    for attribute in variable.attribute_order:
        if attribute not in active:
            active.append(attribute)
    for name, enabled in (
        ("const", variable.const),
        ("state", variable.state),
        ("opsave", variable.opsave),
        ("secure", variable.secure),
    ):
        if enabled and name not in active:
            active.append(name)
    return tuple(active)


class SnapshotAdapter:
    """Builds snapshot key inputs from one loaded SattLineProject.

    Construct once per loaded project; call per unit. All unit identity uses
    the canonical folded language identity after alias resolution. Missing
    source proof fails closed. The adapter never invents formal direction,
    type owners, privacy, trust, or ambiguity; unavailable data stays explicit
    ``UNKNOWN`` and ``NOT_APPLICABLE`` appears only where the language has no
    marker.
    """

    def __init__(self, project: SattLineProject) -> None:
        self._project = project
        self._programs: Mapping[str, SattLineProgram] = project.programs()
        self._index: ProjectIndex | None = None
        self._view_key_by_program_id: dict[int, str] = {
            id(program): view_key for view_key, program in self._programs.items()
        }
        self._lookup_dependencies: Mapping[str, tuple[str, ...]] | None = None

    @property
    def index(self) -> ProjectIndex:
        """The project's resolved index, constructed on first access."""
        if self._index is None:
            self._index = self._project.index
        return self._index

    def _resolve_program(self, unit: str | SattLineProgram) -> SattLineProgram:
        """The loaded program *unit* designates, resolving aliases."""
        if isinstance(unit, SattLineProgram):
            return unit
        return self._project.get(unit)

    def _view_key_for(self, program: SattLineProgram) -> str:
        """The project view key under which *program* is registered."""
        view_key = self._view_key_by_program_id.get(id(program))
        if view_key is None:
            raise KeyError(f"program {program.name!r} is not loaded in this project")
        return view_key

    def _resolve_view(self, name: str) -> str | None:
        """The view key *name* designates after alias resolution, or ``None``."""
        try:
            program = self._project.get(name)
        except KeyError:
            return None
        return self._view_key_by_program_id.get(id(program))

    def _lookup_dependencies_for(self) -> Mapping[str, tuple[str, ...]]:
        """Each unit's effective direct dependency view keys in lookup order."""
        if self._lookup_dependencies is None:
            self._lookup_dependencies = lookup_dependencies_from_programs(
                self._programs,
                resolve_spelling=self._resolve_view,
            )
        return self._lookup_dependencies

    def _source_snapshot_for(self, program: SattLineProgram) -> SourceSnapshot:
        """The exact source proof for *program*, failing closed when absent."""
        path = program.source_path
        if path is None:
            raise StaleProjectError(f"unit {program.name!r} has no recorded source path; its AST cannot be proven")
        snapshot = self._project.source_snapshots.get(path)
        if snapshot is None:
            raise StaleProjectError(f"no source snapshot is recorded for {path}; reload the project to prove its AST")
        return snapshot

    def canonical_unit_key(self, unit: str | SattLineProgram) -> str:
        """The canonical folded language identity of *unit* after alias resolution.

        This is the ``UnitIdentity`` key (CP1252 fold), never a filesystem
        identity or a case-folded view key. Alias spellings resolve through
        :meth:`SattLineProject.get` before the identity is taken.
        """
        program = self._resolve_program(unit)
        return program.identity.key

    def dependency_edges_and_order(
        self,
        unit: str | SattLineProgram,
    ) -> tuple[tuple[DependencyEdgeSignature, ...], tuple[str, ...]]:
        """Resolved direct dependency edges and lookup order for *unit*.

        Returns ``(edges, order)`` where *edges* carries one
        :class:`DependencyEdgeSignature` per resolved direct dependency in
        lookup order and *order* is the tuple of canonical target unit keys in
        the same order. Declared names that designate no loaded unit or are
        unsafe are skipped, matching the shared resolver rules. All keys are
        canonical folded language identities after alias resolution.
        """
        program = self._resolve_program(unit)
        source_key = program.identity.key
        view_key = self._view_key_for(program)
        lookup_dependencies = self._lookup_dependencies_for()
        dependency_view_keys = lookup_dependencies.get(view_key, ())
        edges: list[DependencyEdgeSignature] = []
        order: list[str] = []
        for ordinal, dependency_view_key in enumerate(dependency_view_keys):
            dependency_program = self._programs.get(dependency_view_key)
            if dependency_program is None:
                continue
            target_key = dependency_program.identity.key
            edges.append(
                DependencyEdgeSignature(
                    source_unit_key=source_key,
                    target_unit_key=target_key,
                    lookup_ordinal=ordinal,
                )
            )
            order.append(target_key)
        return tuple(edges), tuple(order)

    def sidecar_fingerprint(self, unit: str | SattLineProgram) -> SidecarFingerprint:
        """The sidecar fingerprint of *unit*'s dependency declarations."""
        program = self._resolve_program(unit)
        return compute_sidecar_fingerprint(program.dependency_declarations)

    def revision_inventory(
        self,
        unit: str | SattLineProgram,
        *,
        unit_kind: UnitKind = UnitKind.UNKNOWN,
    ) -> DeclarationRevisionInventory:
        """Source-proven declaration revision inventory for *unit*.

        Fails closed with :class:`StaleProjectError` when the project's
        recorded source snapshot is missing, unreadable, or stale.
        """
        program = self._resolve_program(unit)
        return project_declaration_revisions(self._project, program, unit_kind=unit_kind)

    def _find_type_owner(
        self,
        datatype_text: str,
        requester: SattLineProgram,
    ) -> tuple[TypeOwnerState, str | None]:
        """Resolve a datatype text to its type owner state and canonical key.

        Scalar datatypes, builtin record specs, and the AnyType generic are
        ``BUILTIN``. User-defined record datatypes resolve through the project
        index's ordered merge view restricted to the DATATYPE namespace,
        matching ``TargetView.lookup_datatype`` semantics: the requester's own
        records first, then direct dependencies in lookup order, with shadowing
        already applied. Module-type definitions are never datatype owners:
        they are invoked, not used as field or formal datatypes, so a
        same-named record and module type always resolve to the record. The
        ``PRIVATE_`` marker is presentation metadata and does not affect
        ordered direct visibility, so no privacy-based skip is applied.
        Anything the merge view does not resolve is ``UNKNOWN``; no owner is
        invented.
        """
        try:
            ScalarDatatype.from_any(datatype_text)
            return TypeOwnerState.BUILTIN, None
        except (ValueError, TypeError):
            pass
        if is_anytype_datatype(datatype_text):
            return TypeOwnerState.BUILTIN, None
        folded = fold_identifier(datatype_text)
        for canonical in BUILTIN_RECORD_SPECS:
            if fold_identifier(canonical) == folded:
                return TypeOwnerState.BUILTIN, None

        merge_view = self.index.ordered_merge_view(requester.name)
        for entry in merge_view.entries:
            definition = entry.definition
            if definition.namespace is not DefinitionNamespace.DATATYPE:
                continue
            if fold_identifier(definition.name) != folded:
                continue
            # Resolve the owner's canonical language identity through the
            # project so a collision-suffixed index owner key never leaks.
            owner_program = self._project.get(definition.program)
            return TypeOwnerState.UNIT, owner_program.identity.key
        return TypeOwnerState.UNKNOWN, None

    def _field_signatures_for(
        self,
        node: DataType,
        requester: SattLineProgram,
    ) -> tuple[FieldSignature, ...]:
        """Field signatures for one record definition's variables."""
        fields: list[FieldSignature] = []
        for ordinal, variable in enumerate(node.var_list):
            state, owner_key = self._find_type_owner(variable.datatype_text, requester)
            fields.append(
                FieldSignature(
                    name_key=variable.name,
                    type_key=variable.datatype_text,
                    type_owner_key=owner_key,
                    type_owner_state=state,
                    ordinal=ordinal,
                    modifiers=_variable_modifiers(variable),
                )
            )
        return tuple(fields)

    def _formal_signatures_for(
        self,
        node: ModuleTypeDef,
        requester: SattLineProgram,
    ) -> tuple[FormalSignature, ...]:
        """Formal signatures for one module type definition's parameters.

        The language model has no formal direction field, so none is invented.
        """
        formals: list[FormalSignature] = []
        for ordinal, variable in enumerate(node.moduleparameters):
            state, owner_key = self._find_type_owner(variable.datatype_text, requester)
            formals.append(
                FormalSignature(
                    name_key=variable.name,
                    type_key=variable.datatype_text,
                    type_owner_key=owner_key,
                    type_owner_state=state,
                    ordinal=ordinal,
                    modifiers=_variable_modifiers(variable),
                )
            )
        return tuple(formals)

    def _build_declaration_signature(
        self,
        definition: ResolvedDefinition,
        revision: DeclarationRevision,
        node: DataType | ModuleTypeDef,
        requester: SattLineProgram,
    ) -> DeclarationSignature:
        """Build one declaration signature from matched index, revision, and AST data."""
        fallback_reasons = _fallback_reasons_for(revision)
        privacy = _privacy_for(node)
        if isinstance(node, DataType):
            fields = self._field_signatures_for(node, requester)
            formals: tuple[FormalSignature, ...] = ()
        else:
            fields = ()
            formals = self._formal_signatures_for(node, requester)

        contract_complete = (
            privacy is not DeclarationPrivacy.UNKNOWN
            and all(field.type_owner_state is not TypeOwnerState.UNKNOWN for field in fields)
            and all(formal.type_owner_state is not TypeOwnerState.UNKNOWN for formal in formals)
        )
        revision_checks_pass = revision.trusted_for_reuse and not fallback_reasons
        if revision_checks_pass and contract_complete:
            trust_state = DeclarationTrustState.TRUSTED
            final_fallback_reasons: tuple[RevisionFallbackReason, ...] = ()
        else:
            trust_state = DeclarationTrustState.UNTRUSTED
            final_fallback_reasons = fallback_reasons
        return DeclarationSignature(
            definition_key=definition.key,
            identity=revision.identity,
            ordinal=revision.occurrence_index,
            datecode=revision.datecode,
            effective_datecode=revision.effective_datecode,
            trust_state=trust_state,
            fallback_reasons=final_fallback_reasons,
            privacy=privacy,
            modifiers=definition.modifiers,
            fields=fields,
            formals=formals,
        )

    def exported_definitions(
        self,
        unit: str | SattLineProgram,
    ) -> tuple[ExportedDefinition, ...]:
        """The unit's own exported declaration signatures.

        Exported definitions are record and module-type declarations, matched
        between the resolved index and the source-proven revision inventory by
        source span. Each carries its source-order ordinal, datecodes, privacy,
        field and formal type owners, fallback reasons, and trust state. The
        ``dependency_ordinal`` is ``0`` because these are the unit's own
        definitions, first in lookup precedence.

        Fails closed with :class:`StaleProjectError` when an index definition,
        a revision fact, and the AST node cannot be joined: omitting a
        definition would silently drop it from the export fingerprint, so a
        join mismatch is reported instead.
        """
        program = self._resolve_program(unit)
        inventory = self.revision_inventory(program)

        revisions_by_span: dict[int, DeclarationRevision] = {}
        for revision in inventory.revisions:
            if revision.kind not in _EXPORTED_KINDS:
                continue
            if revision.full_range is None:
                raise StaleProjectError(
                    f"exported revision fact for {revision.name!r} has no source range; "
                    "the source proof and loaded AST disagree"
                )
            span_start = revision.full_range.start
            if span_start in revisions_by_span:
                raise StaleProjectError(
                    f"duplicate revision span start {span_start} for exported declarations "
                    f"({revisions_by_span[span_start].name!r} and {revision.name!r}); "
                    "the source proof is ambiguous"
                )
            revisions_by_span[span_start] = revision

        nodes_by_span: dict[int, DataType | ModuleTypeDef] = {}
        for _kind, _path_key, _qualified_path_key, node in _walk_declaration_paths(program.code, (), (), {}):
            if not isinstance(node, (DataType, ModuleTypeDef)):
                continue
            if node.declaration_span is None:
                raise StaleProjectError(
                    f"exported AST node {node.name!r} has no declaration span; "
                    "the loaded AST and project index disagree"
                )
            span_start = node.declaration_span.start
            if span_start in nodes_by_span:
                raise StaleProjectError(
                    f"duplicate AST node span start {span_start} for exported declarations "
                    f"({nodes_by_span[span_start].name!r} and {node.name!r}); "
                    "the loaded AST is ambiguous"
                )
            nodes_by_span[span_start] = node

        definitions = self.index.definitions_for(program.name)
        exported: list[ExportedDefinition] = []
        matched_revision_spans: set[int] = set()
        for definition in definitions:
            if definition.namespace not in _EXPORTED_NAMESPACES:
                continue
            if definition.span is None:
                raise StaleProjectError(
                    f"index definition {definition.key!r} has no source span; the project index and loaded AST disagree"
                )
            span_start = definition.span.start
            revision = revisions_by_span.get(span_start)
            if revision is None:
                raise StaleProjectError(
                    f"index definition {definition.key!r} has no matching revision fact at "
                    f"source offset {span_start}; the project index and source proof disagree"
                )
            node = nodes_by_span.get(span_start)
            if node is None:
                raise StaleProjectError(
                    f"index definition {definition.key!r} has no matching AST node at "
                    f"source offset {span_start}; the project index and loaded AST disagree"
                )
            matched_revision_spans.add(span_start)
            signature = self._build_declaration_signature(definition, revision, node, program)
            exported.append(ExportedDefinition(definition=signature, dependency_ordinal=0))

        # Reverse check: every exported-kind revision fact must have been
        # claimed by an index definition. An unclaimed revision means the
        # index missed a declaration the source proof recorded.
        for span_start, revision in revisions_by_span.items():
            if span_start not in matched_revision_spans:
                raise StaleProjectError(
                    f"revision fact for {revision.name!r} at source offset {span_start} "
                    "has no matching index definition; the source proof and project index disagree"
                )
        return tuple(exported)

    def _all_visible_exported_definitions(
        self,
        program: SattLineProgram,
    ) -> tuple[tuple[ExportedDefinition, ...], tuple[str, ...]]:
        """Every exported definition visible to *program*, with lookup ordinals.

        Returns ``(definitions, dependency_order)``. The unit's own definitions
        carry ``dependency_ordinal=0``; definitions from the dependency at
        lookup position ``i`` carry ``dependency_ordinal=i + 1``.
        *dependency_order* is the tuple of canonical dependency unit keys in
        lookup order.
        """
        own = self.exported_definitions(program)
        _edges, dependency_order = self.dependency_edges_and_order(program)
        view_key = self._view_key_for(program)
        lookup_dependencies = self._lookup_dependencies_for()
        dependency_view_keys = lookup_dependencies.get(view_key, ())

        all_definitions: list[ExportedDefinition] = list(own)
        for lookup_position, dependency_view_key in enumerate(dependency_view_keys):
            dependency_program = self._programs.get(dependency_view_key)
            if dependency_program is None:
                continue
            dependency_ordinal = lookup_position + 1
            for exported in self.exported_definitions(dependency_program):
                all_definitions.append(
                    ExportedDefinition(
                        definition=exported.definition,
                        dependency_ordinal=dependency_ordinal,
                    )
                )
        return tuple(all_definitions), dependency_order

    def referenced_boundary(
        self,
        unit: str | SattLineProgram,
    ) -> ReferencedBoundaryFingerprint:
        """The referenced boundary fingerprint from actual references and name lookup.

        Collects the definition keys that *unit*'s resolved references actually
        selected, builds name lookup entries from the ordered merge view, and
        hashes only the definitions used by references or name lookup. Every
        merge-view entry for a name joins its ``candidate_keys`` in merge
        order, so shadowed alternatives retain their signatures and an edit to
        a shadowed definition changes the boundary digest.

        Only exported-namespace (DATATYPE/MODULETYPE) reference targets join
        ``boundary_keys``: their signatures must be present in the visible
        pool. Own-unit non-exported targets (variables, parameters, fields,
        the program itself) are already covered by the unit source hash and
        are not reported missing. Targets that are children of an exported
        definition (fields and parameters below a ``TypeDef:`` path segment)
        are covered by the parent's exported signature, which includes
        ``FieldSignature`` and ``FormalSignature`` entries for every child.
        Builtin definitions (owner ``<builtin>``) are synthetic and stable
        across runs, so they are skipped like own-unit targets. External
        non-exported targets that are not children of an exported definition
        and keys that resolve to no index definition stay explicitly missing
        so the boundary fails closed rather than hiding a real external
        dependency.
        """
        program = self._resolve_program(unit)
        all_definitions, dependency_order = self._all_visible_exported_definitions(program)
        requester_key = program.identity.key

        boundary_keys: set[str] = set()
        for reference in self.index.references_for(program.name):
            if reference.target_key is None:
                continue
            target = self.index.definition(reference.target_key)
            if target is None:
                # The key resolves to no index definition; keep it explicitly
                # missing rather than silently dropping a real dependency.
                boundary_keys.add(reference.target_key)
                continue
            if target.namespace in _EXPORTED_NAMESPACES:
                boundary_keys.add(reference.target_key)
                continue
            # Non-exported namespace. Own-unit targets are covered by the unit
            # source hash. Targets that are children of an exported definition
            # (record type or module type, marked by a TypeDef: path segment)
            # are covered by the parent's exported signature, which includes
            # FieldSignature and FormalSignature entries for every child.
            # Builtin definitions are synthetic and stable across runs (their
            # signatures derive from the parser's builtin tables, which change
            # only with the parser version already in the cache key). All
            # three cases are skipped. Other external non-exported targets
            # (program-level variables, parameters, program references) cannot
            # be represented in the exported pool and stay explicitly missing
            # so the boundary fails closed rather than hiding a real dependency.
            if target.program == BUILTIN_DEFINITION_OWNER:
                continue
            if any(segment.startswith("TypeDef:") for segment in target.module_path):
                continue
            target_program = self._project.get(target.program)
            if target_program.identity.key == requester_key:
                continue
            boundary_keys.add(reference.target_key)

        # Group ALL merge-view entries by (namespace, folded name), preserving
        # merge order within each group. Shadowed alternatives stay visible in
        # candidate_keys so their signatures join the boundary digest.
        groups: dict[tuple[DefinitionNamespace, str], list[OrderedMergeEntry]] = {}
        for entry in self.index.ordered_merge_view(program.name).entries:
            definition = entry.definition
            if definition.namespace not in _EXPORTED_NAMESPACES:
                continue
            group_key = (definition.namespace, fold_identifier(definition.name))
            groups.setdefault(group_key, []).append(entry)

        lookup_entries: list[NameLookupEntry] = []
        for (_namespace, name_key), entries in groups.items():
            candidate_keys = tuple(entry.definition.key for entry in entries)
            selected_entry = next((entry for entry in entries if entry.selected), None)
            selected_key = selected_entry.definition.key if selected_entry is not None else None
            state = NameLookupState.RESOLVED if selected_key is not None else NameLookupState.UNRESOLVED
            lookup_entries.append(
                NameLookupEntry(
                    name_key=name_key,
                    candidate_keys=candidate_keys,
                    selected_key=selected_key,
                    state=state,
                )
            )

        return compute_referenced_boundary_fingerprint(
            all_definitions,
            boundary_keys,
            lookup_entries,
            dependency_order,
        )

    def unit_snapshot_key(self, unit: str | SattLineProgram) -> UnitSnapshotKey:
        """The unit snapshot key for *unit*.

        Fails closed with :class:`StaleProjectError` when the exact source
        proof is missing. All identity inputs use canonical folded language
        identities after alias resolution.
        """
        program = self._resolve_program(unit)
        source = self._source_snapshot_for(program)
        edges, dependency_order = self.dependency_edges_and_order(program)
        exported = self.exported_definitions(program)
        return compute_unit_snapshot_key(
            unit_key=program.identity.key,
            source=source,
            sidecar=program.dependency_declarations,
            dependency_edges=edges,
            exported_definitions=exported,
            dependency_order=dependency_order,
        )

    def unit_analysis_key(self, unit: str | SattLineProgram) -> UnitAnalysisKey:
        """The unit analysis key pairing the unit snapshot with its referenced boundary."""
        program = self._resolve_program(unit)
        snapshot = self.unit_snapshot_key(program)
        boundary = self.referenced_boundary(program)
        return compute_unit_analysis_key(snapshot, boundary)

    def unit_datecode_digest(self, unit: str | SattLineProgram) -> str | None:
        """Datecode-based content digest for *unit*, or ``None`` when untrusted.

        Hashes the sorted ``(identity_key, effective_datecode)`` pairs of every
        declaration revision in the unit that carries a datecode. Datecodes are
        the authoritative version token: when a declaration's effective
        datecode is unchanged, its content is unchanged. This avoids hashing
        source text or walking definition signatures. Qualified identity keys
        include occurrence indices, so repeated sibling occurrences remain
        distinct without a separate digest suffix.

        Revisions whose datecode presence is ``NOT_APPLICABLE`` (module
        instances, whose content is covered by the parent module's datecode)
        are skipped. Returns ``None`` (fail closed) when any datecode-carrying
        revision is not ``trusted_for_reuse``: missing datecode, datecode
        conflict, duplicate identity, or incomplete source range. Callers must
        treat ``None`` as "cache bypass" rather than computing a fallback
        digest.
        """
        program = self._resolve_program(unit)
        inventory = self.revision_inventory(program)
        entries: list[tuple[str, int]] = []
        for revision in inventory.revisions:
            if revision.datecode_presence is DatecodePresence.NOT_APPLICABLE:
                continue
            if not revision.trusted_for_reuse or revision.effective_datecode is None:
                return None
            identity_key = ".".join(str(part) for part in revision.identity_key)
            entries.append((identity_key, revision.effective_datecode))
        entries.sort()
        payload = json.dumps(entries, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def boundary_datecode_digest(self, unit: str | SattLineProgram) -> str | None:
        """Datecode-based boundary digest for *unit*'s dependencies, or ``None``.

        Hashes the sorted ``(definition_key, effective_datecode)`` pairs of
        every visible exported definition from dependency units. Only
        definitions that are ``trusted_for_reuse`` join the digest; any
        untrusted definition causes ``None`` (fail closed).

        Own-unit definitions are excluded: they are covered by
        :meth:`unit_datecode_digest`.
        """
        program = self._resolve_program(unit)
        requester_key = program.identity.key
        all_definitions, _dependency_order = self._all_visible_exported_definitions(program)
        entries: list[tuple[str, int]] = []
        for item in all_definitions:
            sig = item.definition
            if sig.identity.owner_key == requester_key:
                continue
            if not sig.trusted_for_reuse or sig.effective_datecode is None:
                return None
            entries.append((sig.definition_key, sig.effective_datecode))
        entries.sort()
        payload = json.dumps(entries, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()
