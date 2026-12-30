"""The validation phase: what a loaded project says is wrong.

This module owns validation scope and finding aggregation, and nothing about
discovery, parsing, or companion attachment. It reads the assembled registry,
so it is constructed with references to the containers the planner and
assembler fill.

The registry is a live mapping: assembly fills it in post-order, and
``validate_invoked`` rewrites an entry in place after the whole graph exists.
The validator never creates or removes entries.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from sattline_parser.models.ast_model import BasePicture, DataType, ModuleTypeDef, SourceSpan
from sattline_parser.models.datecode import effective_datecode
from sattline_parser.models.walk import unit_declarations
from sattline_parser.names import fold_identifier
from sattline_parser.revisions import (
    DeclarationKind,
    UnitKind,
    datecode_conflict_message,
    datecode_version_groups,
    declaration_group_key,
)
from sattline_parser.validation import validate_basepicture
from sattline_parser.validation.context import ValidationLoadContext
from sattline_parser.validation.declarations import check_type_references
from sattline_parser.validation.diagnostics import Diagnostic, DiagnosticCode
from sattline_parser.validation.type_graph import OwnerKey, RecordDef, RecordResolver, RecordShapeKind
from sattline_parser.validation.validator import validate_moduletype_definitions

from ._cycles import first_cycle
from .errors import ModuleTypeCycleError
from .models import LoadValidation, SattLineProgram
from .plan import ResolvedArtifact
from .reachability import invoked_moduletypes, iter_moduletype_refs
from .resolution import (
    DefinitionNamespace,
    DefinitionResolver,
    DependencyEntryInput,
    datatype_resolver,
    dependency_entries_from_programs,
    moduletype_resolver,
)

__all__ = ["ProjectValidator"]


@dataclass(frozen=True, slots=True)
class _UnitOwnerOf:
    """Owner-aware callback identity shared across equal validator scopes."""

    key: str
    context: ValidationLoadContext

    def __call__(self, datatype: DataType, local: bool) -> OwnerKey:
        if local:
            return ("unit", self.key, None)
        mapped = self.context.owner_key_for_origin(datatype.origin_file, datatype.origin_lib)
        if mapped is not None:
            return mapped
        return ("external", datatype.origin_file, datatype.origin_lib)


def _unproven_record(type_name: str, owner: OwnerKey) -> RecordDef:
    """A record whose shape cannot be proven while its owner is incomplete."""
    return RecordDef(
        name=type_name,
        fields_by_key={},
        shape_known=False,
        owner=owner,
        shape_kind=RecordShapeKind.UNTRANSCRIBED,
    )


@dataclass(frozen=True, slots=True)
class _ProjectRecordResolver:
    """Record resolver callback whose equality follows the shared context."""

    context: ValidationLoadContext
    datatype_resolver: DefinitionResolver[DataType] = field(compare=False, hash=False, repr=False)
    partial_unit_keys: frozenset[str] = frozenset()

    def __call__(self, type_name: str, owner: OwnerKey) -> RecordDef | None:
        if owner[0] != "unit" or owner[1] is None:
            return None
        requester = owner[1]
        selection = self.datatype_resolver.select(
            requester,
            type_name,
            namespace=DefinitionNamespace.DATATYPE,
        )
        if not selection.found or selection.definition is None:
            if requester in self.partial_unit_keys:
                return _unproven_record(type_name, owner)
            return None
        selected_owner = selection.owner if selection.owner is not None else requester
        owner_key: OwnerKey = ("unit", selected_owner, None)
        if requester in self.partial_unit_keys and selected_owner != requester:
            return _unproven_record(type_name, owner_key)
        return self.context.record_def_for(selection.definition, owner_key)


def _source_file_name(program: SattLineProgram) -> str:
    """The code file name for *program*; a loaded program always records one."""
    source_path = program.source_path
    if source_path is None:
        raise AttributeError("'NoneType' object has no attribute 'name'")
    return source_path.name


def _program_origin(program: SattLineProgram) -> tuple[str | None, str | None]:
    """The ``(file_name, library)`` origin pair of one loaded program."""
    file_name = program.code.origin_file
    if file_name is None and program.source_path is not None:
        file_name = program.source_path.name
    library = program.library if program.library is not None else program.code.origin_lib
    return file_name, library


_TYPE_REFERENCE_CODES = frozenset(
    {
        DiagnosticCode.BUILTIN_DATATYPE_TYPO,
        DiagnosticCode.UNKNOWN_DATATYPE_NAME,
        DiagnosticCode.UNKNOWN_MODULETYPE_NAME,
    }
)


class ProjectValidator:
    """Resolve the validation scope and aggregate one project's findings.

    ``registry`` maps plan key to assembled unit; ``resolved_dependencies`` maps
    a plan key to its dependency keys; ``target_plan_keys`` is the set of units
    the caller explicitly asked for. The three containers are owned by the
    loader orchestration and shared by reference.
    """

    def __init__(
        self,
        *,
        validate: LoadValidation,
        registry: dict[str, SattLineProgram],
        resolved_dependencies: Mapping[str, tuple[str, ...]],
        target_plan_keys: set[str],
        lookup_dependencies: Mapping[str, tuple[str, ...]] | None = None,
        dependency_entries: DependencyEntryInput | None = None,
        validation_context: ValidationLoadContext | None = None,
    ) -> None:
        self._validate = validate
        self._registry = registry
        self._resolved_dependencies = resolved_dependencies
        if lookup_dependencies is None:
            lookup_dependencies = {
                key: tuple(reversed(dict.fromkeys(dependencies))) for key, dependencies in resolved_dependencies.items()
            }
        self._lookup_dependencies = lookup_dependencies
        if dependency_entries is None:
            dependency_entries = dependency_entries_from_programs(registry)
        self._target_plan_keys = target_plan_keys
        #: Plan keys whose shallow dependency closure was not loaded. Their type
        #: references cannot be proven missing, because a skipped provider may
        #: declare a name, so unknown-name binding diagnostics are withheld and
        #: the skipped dependency is reported as an unresolved fact instead.
        self._partial_plan_keys: frozenset[str] = frozenset()
        #: Loading closures are used only to decide which owners a structural
        #: check covers. Definition selection uses the ordered direct resolver.
        self._closure_cache: dict[frozenset[str], frozenset[str]] = {}
        self._reachable_from_cache: dict[str, frozenset[str]] = {}
        self._visible_key_cache: dict[str, frozenset[str]] = {}
        self._visible_definitions_cache: dict[str, tuple[tuple[DataType, ...], tuple[ModuleTypeDef, ...]]] = {}
        self._load_context = ValidationLoadContext() if validation_context is None else validation_context
        for plan_key, program in registry.items():
            self._load_context.register_unit_origin(plan_key, *_program_origin(program))
        self._moduletype_resolver: DefinitionResolver[ModuleTypeDef] = moduletype_resolver(
            registry,
            lookup_dependencies,
            dependency_entries=dependency_entries,
        )
        self._datatype_resolver: DefinitionResolver[DataType] = datatype_resolver(
            registry,
            lookup_dependencies,
            dependency_entries=dependency_entries,
        )
        self._record_resolver = _ProjectRecordResolver(
            self._load_context,
            self._datatype_resolver,
            self._partial_plan_keys,
        )

    def set_partial_plan_keys(self, keys: Iterable[str]) -> None:
        """Mark plan keys whose dependency closure is only partially loaded."""
        self._partial_plan_keys = frozenset(keys)
        self._record_resolver = _ProjectRecordResolver(
            self._load_context,
            self._datatype_resolver,
            self._partial_plan_keys,
        )
        self._visible_definitions_cache.clear()

    def _binding_diagnostics(self, basepicture: BasePicture, *, key: str) -> tuple[Diagnostic, ...]:
        """Check declaration type references owned by one unit."""
        datatypes, moduletypes = self._visible_definitions(key)
        binding_diagnostics: list[Diagnostic] = []
        check_type_references(
            basepicture,
            binding_diagnostics,
            external_datatypes=datatypes,
            external_moduletype_defs=moduletypes,
        )
        if key in self._partial_plan_keys:
            binding_diagnostics = [
                diagnostic for diagnostic in binding_diagnostics if diagnostic.code not in _TYPE_REFERENCE_CODES
            ]
        return tuple(binding_diagnostics)

    def _artifact_extra_diagnostics(
        self,
        basepicture: BasePicture,
        *,
        key: str,
        artifact: ResolvedArtifact,
    ) -> tuple[Diagnostic, ...]:
        """Diagnostics that are not the always-on type-reference binding."""
        if self._validate is not LoadValidation.INVOKED:
            return self._program_diagnostics(
                basepicture,
                library=artifact.library,
                file_name=artifact.code_path.name,
                key=key,
            )
        # Module diagnostics need the whole graph. Datecode findings belong to
        # an explicitly selected unit; a library import is not the place to
        # report its own version drift. Ownership comes from the target set, not
        # from discovery order, so a target that was first reached as a
        # dependency still reports its own conflict whatever the target order.
        if key not in self._target_plan_keys:
            return ()
        return tuple(
            self._datecode_conflicts(
                basepicture,
                library=artifact.library,
                file_name=artifact.code_path.name,
            )
        )

    def artifact_diagnostics_loader(
        self,
        basepicture: BasePicture,
        *,
        key: str,
        artifact: ResolvedArtifact,
    ) -> Callable[[], tuple[Diagnostic, ...]]:
        """Build the per-unit diagnostics loader with deferred type binding.

        The non-binding diagnostics still belong to the current validation
        scope and are produced now, while declaration type-reference binding is
        deferred until this unit's diagnostics are read. The result is the same
        ordered tuple as eager assembly would produce.
        """
        self._load_context.register_unit_origin(key, artifact.code_path.name, artifact.library)
        extra = self._artifact_extra_diagnostics(basepicture, key=key, artifact=artifact)
        if extra:

            def loader_with_extra() -> tuple[Diagnostic, ...]:
                return (*self._binding_diagnostics(basepicture, key=key), *extra)

            return loader_with_extra

        def loader() -> tuple[Diagnostic, ...]:
            return self._binding_diagnostics(basepicture, key=key)

        return loader

    def artifact_diagnostics(
        self,
        basepicture: BasePicture,
        *,
        key: str,
        artifact: ResolvedArtifact,
    ) -> tuple[Diagnostic, ...]:
        """Compute a unit's artifact diagnostics eagerly."""
        return self.artifact_diagnostics_loader(basepicture, key=key, artifact=artifact)()

    def assert_no_moduletype_cycles(self) -> None:
        """Reject a module type whose instantiation chain returns to itself.

        A node is one *definition* (owning unit plus folded name), so two
        libraries that reuse a name are two nodes, not one. Each reference is
        resolved by the shared ordered resolver in the unit that holds it, never
        in the unit being checked, because a definition binds to what its own
        file can directly see: itself, then its effective dependency lookup
        list. Checking a wrapper therefore cannot make a dependency's reference
        point at the wrapper's same-named type, and a transitive dependency is
        not directly visible. A local definition wins first.

        The loading closure is used only to decide which owners a structural
        check covers, so an unrelated branch of the registry can never fail this
        unit's load. Only the first cycle matters, and a graph can hold
        exponentially many elementary cycles, so the search stops as soon as it
        finds one.
        """
        edges_by_owner, labels, owners = _moduletype_edges(self._registry, self._moduletype_resolver)
        # One global search decides whether any closure needs the per-unit walk.
        # A project with no recursive module type, which is the normal case,
        # then costs one pass over the edge set instead of a search per unit.
        global_cycle = first_cycle([edge for owner_edges in edges_by_owner.values() for edge in owner_edges])
        if global_cycle is None:
            return
        # A global cycle guarantees that at least one unit closure contains it;
        # the global cycle is only a fallback if that closure search finds none.
        visible_by_key = {key: self.visible_plan_keys(key) for key in self._registry}
        cycle = _first_closure_cycle(visible_by_key, edges_by_owner) or global_cycle
        display = tuple(labels[node] for node in cycle)
        raise ModuleTypeCycleError(owners[cycle[0]], display)

    def validate_invoked(self) -> None:
        """Add diagnostics for the module types each target actually invokes."""
        reachable = invoked_moduletypes(
            self._registry,
            self._target_plan_keys,
            resolver=self._moduletype_resolver,
        )
        for key, program in list(self._registry.items()):
            if key in self._target_plan_keys:
                module_diagnostics = self._validate_code(program.code, key=key)
            else:
                names = reachable.get(key)
                if not names:
                    continue
                visible_datatypes, visible_moduletypes = self._visible_definitions(key)
                owner_of, record_resolver = self._validation_owner_hooks(key)
                module_diagnostics = tuple(
                    diagnostic
                    for diagnostic in validate_moduletype_definitions(
                        program.code,
                        self._invoked_view(program.code, names),
                        external_datatypes=visible_datatypes,
                        external_moduletype_defs=visible_moduletypes,
                        check_depth=False,
                        owner_of=owner_of,
                        record_resolver=record_resolver,
                        validation_context=self._load_context,
                        unit_key=key,
                        partial_unit_keys=self._partial_plan_keys,
                    )
                    if diagnostic.code not in _TYPE_REFERENCE_CODES
                )
            self._registry[key] = program.with_appended_diagnostics(module_diagnostics)

    def apply_scope(self) -> None:
        """Apply this validator's configured scope to an already assembled registry.

        Batch loading assembles every body once with the always-on type
        reference checks, then splits the registry into per-target closures.
        This applies the additional checks for one closure: ``FULL`` validates
        every unit, ``INVOKED`` validates the target and the module types it
        invokes, and ``NONE`` adds nothing. Datecode findings are added before
        invoked module findings, matching the order a single load produces.
        """
        if self._validate is LoadValidation.NONE:
            return
        if self._validate is LoadValidation.FULL:
            for key, program in list(self._registry.items()):
                extra = self._program_diagnostics(
                    program.code,
                    library=program.library,
                    file_name=_source_file_name(program),
                    key=key,
                )
                self._registry[key] = program.with_appended_diagnostics(extra)
            return
        for key in sorted(self._target_plan_keys):
            program = self._registry[key]
            extra = self._datecode_conflicts(
                program.code,
                library=program.library,
                file_name=_source_file_name(program),
            )
            self._registry[key] = program.with_appended_diagnostics(extra)
        self.validate_invoked()

    def _reachable_from(self, key: str) -> frozenset[str]:
        cached = self._reachable_from_cache.get(key)
        if cached is not None:
            return cached
        seen: set[str] = set()
        pending = [key]
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            pending.extend(self._resolved_dependencies.get(current, ()))
        result = frozenset(seen)
        self._reachable_from_cache[key] = result
        return result

    def closure(self, dependencies: Sequence[str]) -> frozenset[str]:
        """Loading-closure plan keys reached by a set of resolved dependencies."""
        memo_key = frozenset(dependencies)
        cached = self._closure_cache.get(memo_key)
        if cached is not None:
            return cached
        closure: set[str] = set()
        for dependency in memo_key:
            closure.update(self._reachable_from(dependency))
        result = frozenset(closure)
        self._closure_cache[memo_key] = result
        return result

    def visible_plan_keys(self, key: str) -> frozenset[str]:
        """Loading-closure plan keys covered by *key*: itself plus transitive deps.

        This is the cycle-check coverage set, not the ordered direct visibility
        used for reference resolution. References see only the current unit and
        its effective dependency lookup list.
        """
        cached = self._visible_key_cache.get(key)
        if cached is None:
            cached = frozenset({key}) | self.closure(self._resolved_dependencies.get(key, ()))
            self._visible_key_cache[key] = cached
        return cached

    def _visible_definitions(self, key: str) -> tuple[tuple[DataType, ...], tuple[ModuleTypeDef, ...]]:
        """External definitions directly visible to *key*, selected by order.

        Each name has one winning definition: the local definition if one
        exists (already validated as part of the picture), otherwise the first
        match in the unit's effective dependency lookup order. The resolver
        reads the live registry, so a definition registered later is observed
        rather than frozen from an earlier empty lookup.
        """
        cached = self._visible_definitions_cache.get(key)
        if cached is not None:
            return cached
        datatypes: list[DataType] = []
        for owner in reversed(self._datatype_resolver.owner_order(key)):
            if owner == key:
                continue
            program = self._registry.get(owner)
            if program is not None:
                datatypes.extend(self._load_context.declarations_for(program.code)[0])
        moduletypes = tuple(
            definition for owner, definition in self._moduletype_resolver.selected_definitions(key) if owner != key
        )
        result = (tuple(datatypes), moduletypes)
        self._visible_definitions_cache[key] = result
        return result

    def _validation_owner_hooks(
        self,
        key: str,
    ) -> tuple[Callable[[DataType, bool], OwnerKey], RecordResolver]:
        """Owner-aware type-graph inputs for validating one unit."""
        return _UnitOwnerOf(key, self._load_context), self._record_resolver

    def _validate_code(self, code: BasePicture, *, key: str) -> tuple[Diagnostic, ...]:
        visible_datatypes, visible_moduletypes = self._visible_definitions(key)
        owner_of, record_resolver = self._validation_owner_hooks(key)
        return tuple(
            diagnostic
            for diagnostic in validate_basepicture(
                code,
                external_datatypes=visible_datatypes,
                external_moduletype_defs=visible_moduletypes,
                check_depth=False,
                owner_of=owner_of,
                record_resolver=record_resolver,
                validation_context=self._load_context,
                unit_key=key,
                partial_unit_keys=self._partial_plan_keys,
            )
            if diagnostic.code not in _TYPE_REFERENCE_CODES
        )

    @staticmethod
    def _invoked_view(basepicture: BasePicture, names: set[str]) -> BasePicture:
        """A view for selecting module types and collecting their SFC names."""
        _datatypes, moduletypes = unit_declarations(basepicture)
        selected = [moduletype for moduletype in moduletypes if fold_identifier(moduletype.name) in names]
        return replace(
            basepicture,
            datatype_defs=[],
            moduletype_defs=selected,
            moduleparameters=[],
            submodules=[],
            moduledef=None,
            modulecode=None,
            localvariables=[],
        )

    def _program_diagnostics(
        self,
        basepicture: BasePicture,
        *,
        library: str | None,
        file_name: str,
        key: str,
    ) -> tuple[Diagnostic, ...]:
        if self._validate is LoadValidation.NONE:
            return ()
        diagnostics = list(self._validate_code(basepicture, key=key))
        diagnostics.extend(
            self._datecode_conflicts(
                basepicture,
                library=library,
                file_name=file_name,
            )
        )
        return tuple(diagnostics)

    def _datecode_conflicts(
        self,
        basepicture: BasePicture,
        *,
        library: str | None,
        file_name: str,
    ) -> list[Diagnostic]:
        """Report a name this unit declares with two different datecodes.

        A declaration shadows a same-named declaration held by a dependency, so
        versions held by other units never conflict with this one. Only the
        unit's own declarations are compared.
        """
        source_label = f"{library}/{file_name}"
        local_datatypes, local_moduletypes = self._load_context.declarations_for(basepicture)
        moduletype_versions = datecode_version_groups(
            (
                (
                    declaration_group_key(
                        owner_key=source_label,
                        library_key=library,
                        unit_kind=UnitKind.UNKNOWN,
                        kind=DeclarationKind.MODULE_TYPE,
                        name=moduletype.name,
                    ),
                    moduletype.datecode,
                    source_label,
                )
                for moduletype in local_moduletypes
            ),
            effective=effective_datecode,
        )
        datatype_versions = datecode_version_groups(
            (
                (
                    declaration_group_key(
                        owner_key=source_label,
                        library_key=library,
                        unit_kind=UnitKind.UNKNOWN,
                        kind=DeclarationKind.RECORD,
                        name=datatype.name,
                    ),
                    datatype.datecode,
                    source_label,
                )
                for datatype in local_datatypes
            ),
            effective=effective_datecode,
        )

        conflicts: list[Diagnostic] = []
        reported: set[tuple[object, ...]] = set()

        def conflict_for(
            declaration_kind: DeclarationKind,
            kind: str,
            name: str,
            datecode: int | None,
            versions: dict[tuple[object, ...], dict[int, set[str]]],
            span: SourceSpan | None,
        ) -> None:
            key = declaration_group_key(
                owner_key=source_label,
                library_key=library,
                unit_kind=UnitKind.UNKNOWN,
                kind=declaration_kind,
                name=name,
            )
            if key in reported:
                return
            conflict = _datecode_conflict(
                kind,
                name,
                datecode,
                versions.get(key),
                source_label=source_label,
                span=span,
            )
            if conflict is not None:
                reported.add(key)
                conflicts.append(conflict)

        for moduletype in local_moduletypes:
            conflict_for(
                DeclarationKind.MODULE_TYPE,
                "moduletype",
                moduletype.name,
                moduletype.datecode,
                moduletype_versions,
                moduletype.declaration_span,
            )
        for datatype in local_datatypes:
            conflict_for(
                DeclarationKind.RECORD,
                "datatype",
                datatype.name,
                datatype.datecode,
                datatype_versions,
                datatype.declaration_span,
            )
        return conflicts


def _first_closure_cycle(
    visible_by_key: Mapping[str, frozenset[str]],
    edges_by_owner: Mapping[str, Sequence[tuple[str, str]]],
) -> tuple[str, ...] | None:
    """The first cycle inside any unit's loading-closure coverage, or ``None``."""
    for visible_keys in visible_by_key.values():
        edges = [edge for owner_key in sorted(visible_keys) for edge in edges_by_owner.get(owner_key, ())]
        cycle = first_cycle(edges)
        if cycle is not None:
            return cycle
    return None


def _moduletype_edges(
    programs: Mapping[str, SattLineProgram],
    resolver: DefinitionResolver[ModuleTypeDef],
) -> tuple[dict[str, tuple[tuple[str, str], ...]], dict[str, str], dict[str, str]]:
    """The instantiation edges of every definition, grouped by owning unit.

    A node is one definition, identified by its owning unit and folded name, so
    two units may each define a type of the same name without becoming a
    cycle. Each definition's references use the shared ordered direct resolver
    in the unit that holds it, so a reference binds only to what its own file
    sees. Missing and private references contribute no edge. Returns the edges
    grouped by the source definition's owner, plus the display name and owning
    unit of every node the cycle report needs.
    """
    labels: dict[str, str] = {}
    owners: dict[str, str] = {}
    edges_by_owner: dict[str, list[tuple[str, str]]] = {}

    def node_for(owner_key: str, moduletype: ModuleTypeDef) -> str:
        node = f"{owner_key}\x00{fold_identifier(moduletype.name)}"
        labels.setdefault(node, moduletype.name)
        owners.setdefault(node, programs[owner_key].name)
        return node

    for owner_key, program in programs.items():
        outgoing = edges_by_owner.setdefault(owner_key, [])
        _datatypes, moduletypes = unit_declarations(program.code)
        for moduletype in moduletypes:
            node = node_for(owner_key, moduletype)
            for reference in iter_moduletype_refs(moduletype.submodules):
                selection = resolver.select(owner_key, reference, namespace=DefinitionNamespace.MODULETYPE)
                if selection.definition is None or selection.owner is None or not selection.found:
                    continue
                outgoing.append((node, node_for(selection.owner, selection.definition)))
    return {owner_key: tuple(edges) for owner_key, edges in edges_by_owner.items()}, labels, owners


def _datecode_conflict(
    kind: str,
    name: str,
    datecode: int | None,
    known: dict[int, set[str]] | None,
    *,
    source_label: str,
    span: SourceSpan | None,
) -> Diagnostic | None:
    if datecode is None or not known:
        return None
    effective = effective_datecode(datecode)
    message = datecode_conflict_message(
        kind,
        name,
        datecode,
        known,
        source_label=source_label,
        effective=effective,
    )
    if message is None:
        return None
    return Diagnostic(
        code=DiagnosticCode.DATECODE_CONFLICT,
        message=message,
        span=span,
    )
