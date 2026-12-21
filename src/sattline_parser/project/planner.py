"""The discovery phase: resolve a target set into an ordered plan.

The planner resolves names to files, reads dependency sidecars, and walks into
each dependency on an explicit stack. It never parses a body, so the whole
closure is known before any parse work starts. Plans are appended when a unit
finishes, which makes the plan list post-order, and no chain length can exhaust
the Python call stack.

Identity is explicit here. A plan is keyed by the resolved artifact, and the
active stack holds artifacts, not names. Cycle detection therefore follows
physical files: a name that resolves to a different file is not a cycle, and two
different names that resolve to one file cannot hide one. The diagnostic still
reports the logical names that formed the loop, because that is what a reader can
act on.

A dependency is resolved through the caller's ordered roots, so one name reaches
one body in a load. The stack is keyed by artifact, not name, because two
different names can resolve to one file (an alias or a symlink), which a name
key would miss. Every name that reached a body is recorded, so the loader can
keep an alias as a name for the same unit.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from sattline_parser.names import fold_identifier
from sattline_parser.source_io import read_text_cp1252

from ._cycles import canonical_cycle
from .dependencies import DependencyDeclarations, DependencyEntry, parse_dependency_text
from .discovery import ProjectLookup
from .errors import (
    DependencyCycleError,
    DependencyNotFoundError,
    DependencyParseError,
    ProjectLoadError,
    clone_load_error,
)
from .formats import ALL_DEPS_EXTENSIONS, CompanionIndex, code_ext_candidates, find_companion_beside
from .identity import ArtifactIdentity
from .load_stats import LoadStatsTracker
from .models import LoadDiagnosticKind, LoadMode, SidecarState
from .plan import Plan, ResolvedArtifact

__all__ = ["ProjectPlanner", "UnresolvedPlanDependency", "read_dependency_declarations", "read_dependency_names"]


def read_dependency_declarations(deps_path: Path) -> DependencyDeclarations:
    """Read a ``.l`` / ``.z`` dependency file into raw entries and lookup order.

    Each non-blank line is one dependency name; lines are trimmed, blank lines
    are ignored, and declaration order is preserved. Raw entries retain source
    positions, duplicates, and normalization facts.
    """
    return parse_dependency_text(read_text_cp1252(deps_path))


def read_dependency_names(deps_path: Path) -> tuple[str, ...]:
    """Read a ``.l`` / ``.z`` dependency file into declared dependency names.

    Each non-blank line is one dependency name; lines are trimmed, blank lines
    are ignored, and declaration order is preserved, including duplicates.
    """
    return read_dependency_declarations(deps_path).spellings


@dataclass(slots=True)
class _Pending:
    """One unit being planned: its artifact and the work still outstanding.

    ``pending`` holds the effective dependency entries not yet visited in
    lookup order and ``resolved`` the plan keys already planned. A stack of
    these replaces recursion, so a long chain cannot exhaust the Python stack.
    """

    name: str
    declared_by: str | None
    artifact: ResolvedArtifact
    identity: ArtifactIdentity
    pending: deque[DependencyEntry]
    resolved: list[str]
    entry: DependencyEntry | None = None
    resolved_by_name: dict[str, str] = field(default_factory=dict[str, str])
    #: Shallow planning keeps direct dependencies at depth one; only the root
    #: frame sits at depth zero and records depth-two declarations as unresolved.
    depth: int = 0


@dataclass(frozen=True, slots=True)
class UnresolvedPlanDependency:
    """One dependency declared beyond the shallow resolution scope.

    The declaration was read from a loaded direct dependency's sidecar and is
    kept with the plan key that owns it. The skipped provider body and sidecar
    are never resolved, read, or planned.
    """

    owner_key: str
    entry: DependencyEntry


def _cycle_display_names(spellings: Sequence[str]) -> tuple[str, ...]:
    """Fold a cycle path for display, keeping language-distinct units apart.

    The ordinary project view key is ``str.casefold``, which is what existing
    cycle messages use. Two units can share that key while remaining distinct
    under :func:`fold_identifier`, such as ``Straße`` and ``STRASSE``; using the
    shared key would render the loop as a self-dependency. If any such pair is
    present, the whole path uses the language identity so one message never
    mixes two folding rules.
    """
    casefolded = [spelling.casefold() for spelling in spellings]
    identities: dict[str, set[str]] = {}
    for spelling, key in zip(spellings, casefolded, strict=True):
        identities.setdefault(key, set()).add(fold_identifier(spelling))
    if all(len(group) == 1 for group in identities.values()):
        return tuple(casefolded)
    return tuple(fold_identifier(spelling) for spelling in spellings)


class ProjectPlanner:
    """Resolve a target set into post-order plans without parsing anything."""

    def __init__(
        self,
        *,
        lookup: ProjectLookup,
        mode: LoadMode,
        debug: Callable[[str], None] | None,
        diagnose: Callable[..., None],
        artifact_resolver: ArtifactResolver | None = None,
        companions: CompanionIndex | None = None,
        strict: bool = True,
        stats: LoadStatsTracker | None = None,
    ) -> None:
        self._lookup = lookup
        self._mode = mode
        self._strict = strict
        self._debug = debug
        self._diagnose = diagnose
        self._artifact_resolver = artifact_resolver or self.resolve_artifact
        self._stats = LoadStatsTracker() if stats is None else stats
        #: The per-load companion directory index, shared with the assembler so
        #: the sidecar family probe and the two companion roles cost one scan per
        #: directory.
        self._companions = companions if companions is not None else CompanionIndex()
        #: Post-order plans: every dependency precedes its consumer.
        self.plans: list[Plan] = []
        #: Plan key -> the plan keys of its resolved effective dependencies in lookup order.
        self.resolved_dependencies: dict[str, tuple[str, ...]] = {}
        #: Plan key -> its effective direct dependency keys in lookup order.
        self.lookup_dependencies: dict[str, tuple[str, ...]] = {}
        #: Plan key -> owning dependency plan key -> the supplying entry.
        self.dependency_entries: dict[str, dict[str, DependencyEntry]] = {}
        #: The plan keys of the explicitly requested units.
        self.target_plan_keys: set[str] = set()
        #: Every spelling that reached a plan, folded view key -> (spelling, plan
        #: key). One body can be reached under several names (an alias or a
        #: symlink), and every spelling is kept so a declared dependency name can
        #: be resolved back to the unit it named.
        self.resolved_names: dict[str, tuple[str, str]] = {}
        self._planned: set[ArtifactIdentity] = set()
        #: Plan key -> the dependency sidecar the plan actually read. A later
        #: visit to the same body is an alias only when its prefix resolves a
        #: different sidecar; a second visit under the same prefix read the same
        #: file and has nothing unused to report.
        self._read_sidecars: dict[str, Path | None] = {}
        #: Declared dependencies outside the shallow target's direct dependency
        #: set, in deterministic discovery order. Ordinary closure loads leave
        #: this empty.
        self.unresolved_dependencies: list[UnresolvedPlanDependency] = []
        #: The active plan stack: artifact identity -> the name that entered it.
        #: Insertion order is the dependency chain.
        self._loading: dict[ArtifactIdentity, str] = {}
        #: Keys inserted into ``resolved_names`` by the active planning
        #: transaction, so a failed target rolls its aliases back.
        self._name_log: list[str] | None = None

    def _dbg(self, message: str) -> None:
        if self._debug is not None:
            self._debug(message)

    def resolve(self, targets: Sequence[str]) -> None:
        """Plan every target and its transitive dependencies, in post-order."""
        self._report_unusable_names()
        for target in targets:
            self.target_plan_keys.add(self._plan(target, declared_by=None))

    def resolve_shallow(self, target: str) -> str:
        """Plan *target* plus its direct dependencies only.

        The target's sidecar names its direct dependencies, which are resolved
        and planned normally. Each loaded direct dependency's sidecar is read,
        but a declared dependency outside that directly needed set is recorded
        in :attr:`unresolved_dependencies` instead of being resolved or opened.
        """
        self._report_unusable_names()
        key = self._plan(target, declared_by=None, shallow=True)
        self.target_plan_keys.add(key)
        return key

    def resolve_many(self, targets: Sequence[str]) -> tuple[dict[str, str], dict[str, ProjectLoadError]]:
        """Plan every target independently, sharing every body already planned.

        A target whose own discovery fails does not stop the others. Bodies
        that were fully planned before the failure stay planned and are reused,
        while an artifact whose frame never closed is rolled back by
        :meth:`_plan`, so a later target can plan it cleanly. The return value
        is ``(successes, failures)``, each keyed by the target spelling the
        caller supplied.
        """
        try:
            self._report_unusable_names()
        except ProjectLoadError as exc:
            return {}, {target: clone_load_error(exc) for target in targets}
        successes: dict[str, str] = {}
        failures: dict[str, ProjectLoadError] = {}
        for target in targets:
            try:
                key = self._plan(target, declared_by=None)
            except ProjectLoadError as exc:
                failures[target] = exc
            else:
                successes[target] = key
                self.target_plan_keys.add(key)
        return successes, failures

    def _report_unusable_names(self) -> None:
        """Report a code file whose stem can never be a unit name.

        The resolver refuses a name outside the identifier charset, so a file
        such as ``Pump.v2.s`` cannot load as a unit however the target was
        chosen. Reporting it as a load diagnostic keeps a whole-tree load alive
        and names the file once, instead of failing the load on a target the
        resolver could only refuse.
        """
        candidates = code_ext_candidates(self._mode, strict=self._strict)
        for path in self._lookup.unusable_code_files():
            if path.suffix.lower() not in candidates:
                continue
            self._diagnose(
                LoadDiagnosticKind.SKIPPED_FILE,
                path.stem,
                f"{path.name!r} is not a unit name; not loaded as a target",
                path,
            )

    def _plan(self, name: str, *, declared_by: str | None, shallow: bool = False) -> str:
        """Plan one unit and its closure and return its plan key.

        The walk is iterative: each unit is a frame on an explicit stack, so a
        dependency chain of any legal length is planned without growing the
        Python call stack. Plans are appended when a frame finishes, which keeps
        :attr:`plans` post-order.

        In shallow mode the root frame is at depth zero and every opened direct
        dependency is at depth one. A direct dependency's declaration that is
        not one of the root's effective dependencies is recorded as unresolved
        and never opened, so its body and sidecar stay untouched.
        """
        previous_log = self._name_log
        name_log: list[str] = []
        self._name_log = name_log
        plan_count = len(self.plans)
        unresolved_count = len(self.unresolved_dependencies)
        stack: list[_Pending] = []
        try:
            root = self._open(name, declared_by=declared_by)
            if isinstance(root, str):
                return root
            stack.append(root)
            in_scope_names: frozenset[str] = self._shallow_scope_names(root) if shallow else frozenset()
            while True:
                frame = stack[-1]
                if frame.pending:
                    dependency = frame.pending.popleft()
                    if shallow and frame.depth >= 1 and dependency.folded_name not in in_scope_names:
                        self._note_unresolved(frame, dependency)
                        continue
                    child = self._open(
                        dependency.delivered_name,
                        declared_by=frame.name,
                        entry=dependency,
                        depth=1 if shallow else 0,
                    )
                    if isinstance(child, str):
                        frame.resolved.append(child)
                        frame.resolved_by_name[dependency.folded_name] = child
                    else:
                        frame.resolved_by_name[dependency.folded_name] = child.identity.key
                        stack.append(child)
                    continue
                finished = stack.pop()
                key = self._close(finished)
                if not stack:
                    return key
                stack[-1].resolved.append(key)
        except BaseException:
            # Roll the whole failed target transaction back: no frame, closed
            # plan, sidecar record, or alias name from a failed target may stay
            # visible to a later target.
            for frame in stack:
                self._planned.discard(frame.identity)
                self._read_sidecars.pop(frame.identity.key, None)
            created = self.plans[plan_count:]
            del self.plans[plan_count:]
            del self.unresolved_dependencies[unresolved_count:]
            created_keys = {plan.key for plan in created}
            for key in created_keys:
                self.resolved_dependencies.pop(key, None)
                self.lookup_dependencies.pop(key, None)
                self.dependency_entries.pop(key, None)
                self._read_sidecars.pop(key, None)
            if created_keys:
                self._planned = {identity for identity in self._planned if identity.key not in created_keys}
            for recorded_key in reversed(name_log):
                self.resolved_names.pop(recorded_key, None)
            raise
        finally:
            self._name_log = previous_log
            # A failed load leaves no active chain behind, so the cycle report of
            # a later visit starts from that visit's own root.
            self._loading.clear()

    def _shallow_scope_names(self, root: _Pending) -> frozenset[str]:
        """Names that stay inside the shallow root's directly needed set."""
        direct = frozenset(entry.folded_name for entry in root.artifact.dependency_declarations.effective)
        return direct | {fold_identifier(root.name), fold_identifier(root.artifact.code_path.stem)}

    def _note_unresolved(self, frame: _Pending, dependency: DependencyEntry) -> None:
        """Record one direct dependency's out-of-scope declaration."""
        self.unresolved_dependencies.append(UnresolvedPlanDependency(owner_key=frame.identity.key, entry=dependency))

    def _open(
        self,
        name: str,
        *,
        declared_by: str | None,
        entry: DependencyEntry | None = None,
        depth: int = 0,
    ) -> _Pending | str:
        """Resolve *name* and start its frame, or return an existing plan key.

        The body is resolved before the sidecar, so a spelling that reaches a
        body this load already planned is an alias: its declarations are never
        read, and an unreadable alias sidecar cannot fail a load that the body
        alone survives. A spelling that reaches the same prefix the plan read is
        the same library seen twice, not an alias. The cycle check follows
        physical files, because a name that resolves to a file already on the
        active stack is a cycle.
        """
        display_name = entry.logical_name if entry is not None else name
        plan_name = entry.delivered_name if entry is not None else name
        program_name = declared_by if declared_by is not None else display_name
        dependency = None if declared_by is None else display_name
        self._dbg(f"Visiting: {display_name}")
        if entry is not None and entry.is_unsafe:
            raise DependencyNotFoundError(
                program_name,
                f"unsafe dependency name {display_name!r}: a unit name may not carry a path or invalid characters",
                dependency=dependency,
            )
        resolved = self._lookup.find_code_with_base(plan_name)
        if resolved is None:
            detail = f"missing code file for {display_name!r}"
            if entry is not None and entry.truncated:
                detail += "; dependency name truncated to 100 bytes"
            raise DependencyNotFoundError(
                program_name,
                detail,
                dependency=dependency,
            )
        code_path, resolved_base = resolved
        identity = ArtifactIdentity.of(code_path)
        if identity in self._loading:
            # The dependency loop returns to a file already being planned, so it
            # has no finite load order. Report the logical names that formed it.
            chain = list(self._loading.items())
            start = next(index for index, entry in enumerate(chain) if entry[0] == identity)
            spellings = [spelling for _, spelling in chain[start:]]
            spellings.append(display_name)
            raise DependencyCycleError(canonical_cycle(_cycle_display_names(spellings)))
        if identity in self._planned:
            self._record_name(plan_name, identity.key, code_path)
            if display_name != plan_name:
                self._record_name(display_name, identity.key, code_path)
            self._report_unused_alias(plan_name, identity.key, code_path)
            return identity.key
        artifact = self._artifact_resolver(
            plan_name,
            program_name=program_name,
            dependency=dependency,
            code_path=code_path,
            resolved_base=resolved_base,
        )
        self._planned.add(identity)
        self._read_sidecars[identity.key] = artifact.deps_path
        self._loading[identity] = display_name
        return _Pending(
            name=plan_name,
            declared_by=declared_by,
            artifact=artifact,
            identity=identity,
            pending=deque(artifact.dependency_declarations.lookup_order),
            resolved=[],
            entry=entry,
            depth=depth,
        )

    def _report_unused_alias(self, name: str, plan_key: str, code_path: Path) -> None:
        """Report a sidecar at an alias prefix whose declarations are not read.

        The body is planned once, under the spelling that reached it first, so a
        sidecar at a *different* prefix has no plan to attach to. The sidecar
        path is resolved but never read: a broken file at the alias prefix must
        not fail a load that the body alone survives, and the operator should
        still learn why a declared name is absent from the registry.

        A second visit under the prefix the plan already read is not an alias:
        it is the same library reached twice, which a diamond or two targets
        sharing a dependency both produce. Its declarations were read on the
        first visit, so nothing is reported.
        """
        sidecar = self._lookup.find_deps_beside(code_path, name)
        if sidecar is None:
            return
        read = self._read_sidecars.get(plan_key)
        if read is not None and ArtifactIdentity.of(read) == ArtifactIdentity.of(sidecar):
            return
        self._diagnose(
            LoadDiagnosticKind.ALIAS_DECLARATIONS_UNUSED,
            name,
            f"{name!r} resolves to already planned body {code_path.name!r}; "
            f"declarations in {sidecar.name!r} are not used",
            sidecar,
        )

    def _close(self, frame: _Pending) -> str:
        """Finish *frame*: append its plan and return its plan key."""
        key = frame.identity.key
        dependencies = tuple(frame.resolved)
        self.plans.append(
            Plan(
                key=key,
                name=frame.name,
                declared_by=frame.declared_by,
                artifact=frame.artifact,
                dependencies=dependencies,
            )
        )
        self.resolved_dependencies[key] = dependencies
        lookup_keys: list[str] = []
        dependency_entries: dict[str, DependencyEntry] = {}
        for entry in frame.artifact.dependency_declarations.lookup_order:
            dependency_key = frame.resolved_by_name.get(entry.folded_name)
            if dependency_key is not None and dependency_key not in dependency_entries:
                lookup_keys.append(dependency_key)
                dependency_entries[dependency_key] = entry
        self.lookup_dependencies[key] = tuple(lookup_keys)
        self.dependency_entries[key] = dependency_entries
        self._record_name(frame.name, key, frame.artifact.code_path)
        if frame.entry is not None and frame.entry.logical_name != frame.name:
            self._record_name(frame.entry.logical_name, key, frame.artifact.code_path)
        del self._loading[frame.identity]
        return key

    def _record_name(self, spelling: str, plan_key: str, code_path: Path) -> None:
        """Remember that *spelling* reached *plan_key*.

        Two spellings that share a project view key but reach different artifacts
        are an ambiguity the casefolded view cannot represent. The first
        resolution is kept and the pair is reported, because the alternative is
        a unit that disappears without a finding.
        """
        key = spelling.casefold()
        existing = self.resolved_names.get(key)
        if existing is None:
            self.resolved_names[key] = (spelling, plan_key)
            if self._name_log is not None:
                self._name_log.append(key)
            return
        if existing[1] == plan_key:
            return
        self._diagnose(
            LoadDiagnosticKind.FOLDED_NAME_COLLISION,
            spelling,
            f"{existing[0]!r} and {spelling!r} fold to one project key but resolve to different "
            f"artifacts; keeping {existing[0]!r}",
            code_path,
        )

    def resolve_artifact(
        self,
        name: str,
        *,
        program_name: str,
        dependency: str | None,
        code_path: Path,
        resolved_base: Path,
    ) -> ResolvedArtifact:
        """Find the sidecar and declared dependencies of an already resolved body.

        The planner resolves the code body first, so it can recognise a spelling
        that reaches an already planned artifact before any sidecar is read.
        Everything else about the artifact is resolved here.
        """
        library = resolved_base.name
        self._report_collisions(name, resolved_base)
        # The sidecar belongs to the selected body's prefix; see
        # ProjectLookup.find_deps_beside.
        deps_path = self._lookup.find_deps_beside(code_path, name)
        sidecar = SidecarState.ABSENT
        if deps_path is None:
            # A sidecar in the other family sits at the body's own prefix. Probe
            # for it directly, because a mode-filtered root-ordered search never
            # sees the other family and official mode would report a plain miss.
            same_prefix = find_companion_beside(code_path, sorted(ALL_DEPS_EXTENSIONS), index=self._companions)
            stray = self._lookup.find_deps(name)
            if same_prefix is not None:
                self._diagnose(
                    LoadDiagnosticKind.SIDECAR_FAMILY_MISMATCH,
                    name,
                    f"sidecar {same_prefix.name!r} does not match the artifact family of body "
                    f"{code_path.name!r}; not paired",
                    same_prefix,
                )
            elif stray is not None:
                self._diagnose(
                    LoadDiagnosticKind.SIDECAR_ELSEWHERE,
                    name,
                    f"sidecar {stray.name!r} is not beside body {code_path.name!r}; not paired",
                    stray,
                )
            else:
                self._diagnose(
                    LoadDiagnosticKind.SIDECAR_MISSING,
                    name,
                    f"no dependency sidecar beside {code_path.name!r}",
                    code_path,
                )
        declarations = self._read_deps(name, deps_path, program_name, dependency)
        dependencies = declarations.spellings
        if deps_path is not None:
            sidecar = SidecarState.PRESENT if declarations.entries else SidecarState.EMPTY
            if sidecar is SidecarState.EMPTY:
                self._diagnose(
                    LoadDiagnosticKind.SIDECAR_EMPTY,
                    name,
                    f"sidecar {deps_path.name!r} declares no dependencies",
                    deps_path,
                )
        return ResolvedArtifact(
            code_path=code_path,
            resolved_base=resolved_base,
            library=library,
            deps_path=deps_path,
            sidecar=sidecar,
            dependencies=dependencies,
            dependency_declarations=declarations,
        )

    def _report_collisions(self, name: str, base: Path) -> None:
        """Report files in *base* whose stems fold to *name*'s unit identity."""
        for collision in self._lookup.collisions_for(name, base):
            names = ", ".join(repr(path.name) for path in collision.paths)
            self._diagnose(
                LoadDiagnosticKind.FOLDED_NAME_COLLISION,
                name,
                f"{names} fold to one unit name; using {collision.winner.name!r}",
                collision.winner,
            )

    def _read_deps(
        self,
        name: str,
        deps_path: Path | None,
        program_name: str,
        dependency: str | None,
    ) -> DependencyDeclarations:
        if deps_path is None:
            return DependencyDeclarations.empty()
        try:
            size = deps_path.stat().st_size
            declarations = read_dependency_declarations(deps_path)
        except (OSError, UnicodeError) as exc:
            raise DependencyParseError(
                program_name,
                f"unable to read dependency file {deps_path.name} for {name!r}",
                dependency=dependency,
                path=deps_path,
            ) from exc
        self._stats.files_stat_ed += 1
        self._stats.sidecar_reads += 1
        self._stats.bytes_read += size
        return declarations


#: The artifact resolver the planner uses: the loader's own method by default.
#: It receives the code path and base the planner already resolved, so a
#: spelling that reaches a planned body never causes a sidecar read.
ArtifactResolver = Callable[..., ResolvedArtifact]
