"""The assembly phase: turn parsed plans into the canonical registry.

Assembly is where a parsed body becomes a :class:`SattLineProgram`: its origin is
stamped, its diagnostics are computed, its definitions are recorded for datecode
conflicts, and its graphics and distribution companions are attached. It runs in
plan order, which is post-order, so every dependency is registered before its
consumer.

Companion loading is injected so a caller can substitute it, and a companion
failure is an artifact failure rather than a load diagnostic: an unreadable file
must never be reported as "no companion".
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from sattline_parser.models.ast_model import BasePicture
from sattline_parser.models.walk import unit_declarations

from .distribution import (
    DistributionParseError,
    parse_distribution_file,
    resolve_distribution_companion_path,
)
from .errors import ArtifactLoadError, DependencyParseError, ProjectLoadError
from .executor import ParseOutcome, rebuild_parse_failure
from .formats import (
    ALL_DISTRIBUTION_EXTENSIONS,
    ALL_GRAPHICS_EXTENSIONS,
    CompanionIndex,
    body_mode,
    companion_extensions_for_code,
    distribution_extensions_for_code,
)
from .graphics_parsing import (
    GraphicsParseError,
    parse_graphics_file,
    resolve_graphics_companion_path,
)
from .models import (
    DistributionData,
    GraphicsModel,
    LoadDiagnosticKind,
    LoadMode,
    ProgramFormat,
    SattLineProgram,
)
from .plan import Plan, dependency_of, program_of
from .scope import ProjectValidator

__all__ = ["ProjectAssembler"]

#: A callback the assembler uses to report a non-fatal load condition.
Diagnose = Callable[[LoadDiagnosticKind, str, str, Path | None], None]


class ProjectAssembler:
    """Build the plan-key registry from parsed bodies and their companions."""

    def __init__(
        self,
        *,
        mode: LoadMode,
        registry: dict[str, SattLineProgram],
        validator: ProjectValidator,
        debug: Callable[[str], None] | None,
        companions: CompanionIndex,
        diagnose: Diagnose,
        strict: bool = True,
        companion_loader: CompanionLoader | None = None,
    ) -> None:
        self._mode = mode
        self._strict = strict
        self._registry = registry
        self._validator = validator
        self._debug = debug
        self._companions = companions
        self._diagnose = diagnose
        self._companion_loader = companion_loader or self._load_companion

    def _dbg(self, message: str) -> None:
        if self._debug is not None:
            self._debug(message)

    def assemble(
        self,
        plans: Sequence[Plan],
        *,
        outcomes: Mapping[str, ParseOutcome],
    ) -> None:
        """Attach every parsed plan to the registry, in plan order."""
        for plan in plans:
            self._assemble_one(plan, outcomes[plan.key])

    def assemble_collecting(
        self,
        plans: Sequence[Plan],
        *,
        outcomes: Mapping[str, ParseOutcome],
    ) -> dict[str, ProjectLoadError]:
        """Attach every plan, returning the failure that stopped each one.

        A plan whose dependency already failed is not assembled: its missing
        definitions could turn a downstream consequence into a misleading
        finding. It inherits the dependency's error instead, so the target
        report names the artifact that actually failed. The registry keeps every
        plan that assembled successfully.
        """
        failures: dict[str, ProjectLoadError] = {}
        for plan in plans:
            blocker = next((failures[dependency] for dependency in plan.dependencies if dependency in failures), None)
            if blocker is not None:
                failures[plan.key] = blocker
                continue
            try:
                self._assemble_one(plan, outcomes[plan.key])
            except ProjectLoadError as exc:
                failures[plan.key] = exc
        return failures

    def _assemble_one(self, plan: Plan, outcome: ParseOutcome) -> None:
        artifact = plan.artifact
        basepicture = outcome.ast
        if basepicture is None:
            error = _parse_failure(
                program_of(plan),
                artifact.code_path.name,
                dependency_of(plan),
                path=artifact.code_path,
                source_line=outcome.source_line,
            )
            cause = outcome.error
            if cause is None and outcome.failure_record is not None:
                cause = rebuild_parse_failure(outcome.failure_record)
            raise error from (cause or RuntimeError(outcome.failure))
        _set_origin(basepicture, file_name=artifact.code_path.name, library=artifact.library)
        self._assemble_body(plan, basepicture)

    def _assemble_body(self, plan: Plan, basepicture: BasePicture) -> None:
        """Attach diagnostics, definitions, and companions, then register."""
        artifact = plan.artifact
        name = plan.name
        program_name = program_of(plan)
        dependency = dependency_of(plan)
        diagnostics = self._validator.artifact_diagnostics(
            basepicture,
            key=plan.key,
            artifact=artifact,
        )
        graphics_path, graphics = self._companion_loader(
            artifact.code_path,
            name=name,
            program_name=program_name,
            dependency=dependency,
        )
        distribution_path, distribution = self._load_distribution(
            artifact.code_path,
            name=name,
            program_name=program_name,
            dependency=dependency,
        )
        self._registry[plan.key] = SattLineProgram(
            name=name,
            code=basepicture,
            graphics=graphics,
            dependencies=artifact.dependencies,
            dependency_declarations=artifact.dependency_declarations,
            format=ProgramFormat(
                mode=body_mode(artifact.code_path.suffix, self._mode),
                code_ext=artifact.code_path.suffix.lower(),
                graphics_ext=graphics_path.suffix.lower() if graphics_path is not None else None,
                deps_ext=artifact.deps_path.suffix.lower() if artifact.deps_path is not None else None,
                distribution_ext=distribution_path.suffix.lower() if distribution_path is not None else None,
            ),
            source_path=artifact.code_path,
            deps_path=artifact.deps_path,
            sidecar=artifact.sidecar,
            library=artifact.library,
            resolved_base=artifact.resolved_base,
            distribution_path=distribution_path,
            distribution=distribution,
            diagnostics=diagnostics,
        )

    def _load_companion(
        self,
        code_path: Path,
        *,
        name: str,
        program_name: str,
        dependency: str | None,
    ) -> tuple[Path | None, GraphicsModel | None]:
        graphics_path = resolve_graphics_companion_path(code_path, mode=self._mode, index=self._companions)
        if graphics_path is None:
            self._report_family_mismatch(
                code_path,
                name=name,
                wanted=companion_extensions_for_code(code_path.suffix, self._mode),
                family=ALL_GRAPHICS_EXTENSIONS,
            )
            if self._strict:
                self._diagnose(
                    LoadDiagnosticKind.GRAPHICS_MISSING,
                    name,
                    f"no graphics companion beside {code_path.name!r}; source loaded without graphics",
                    code_path,
                )
            return None, None
        graphics = _load_graphics(
            self._dbg,
            graphics_path,
            program_name=program_name,
            dependency=dependency,
            name=name,
        )
        return graphics_path, graphics

    def _report_family_mismatch(
        self,
        code_path: Path,
        *,
        name: str,
        wanted: Sequence[str],
        family: frozenset[str],
    ) -> None:
        """Report a companion that sits at the body prefix in the other family.

        The body's suffix decides the artifact family for the whole unit, so the
        companion is not paired. Saying so keeps the missing answer visible: a
        silent ignore would leave ``has_executing_system`` unknown with no
        explanation when a ``.q`` beside a ``.s`` body states the answer.
        """
        other = tuple(sorted(family - set(wanted)))
        stray = self._companions.find(code_path, other)
        if stray is None:
            return
        self._diagnose(
            LoadDiagnosticKind.COMPANION_FAMILY_MISMATCH,
            name,
            f"companion {stray.name!r} does not match the artifact family of body {code_path.name!r}; not paired",
            stray,
        )

    def _load_distribution(
        self,
        code_path: Path,
        *,
        name: str,
        program_name: str,
        dependency: str | None,
    ) -> tuple[Path | None, DistributionData | None]:
        """Read the distribution companion beside the selected body.

        A missing companion answers "unknown" and stays silent: distribution data
        is optional. A companion that exists but does not parse is an artifact
        failure, because an unreadable file must never be reported as "no
        executing system". A companion in the other artifact family is not
        paired and is reported, so the operator can see why the answer is
        unknown.
        """
        distribution_path = resolve_distribution_companion_path(code_path, mode=self._mode, index=self._companions)
        if distribution_path is None:
            self._report_family_mismatch(
                code_path,
                name=name,
                wanted=distribution_extensions_for_code(code_path.suffix, self._mode),
                family=ALL_DISTRIBUTION_EXTENSIONS,
            )
            return None, None
        self._dbg(f"Parsing distribution: {distribution_path}")
        try:
            distribution = parse_distribution_file(distribution_path)
        except (OSError, UnicodeError, DistributionParseError) as exc:
            if dependency is None:
                raise ArtifactLoadError(
                    program_name,
                    f"failed to parse distribution companion {distribution_path.name} for {name!r}: {exc}",
                    path=distribution_path,
                ) from exc
            raise DependencyParseError(
                program_name,
                f"failed to parse distribution companion for dependency {dependency!r}: {exc}",
                dependency=dependency,
                path=distribution_path,
            ) from exc
        return distribution_path, distribution


#: The companion callable the assembler uses: the loader's own method by default.
CompanionLoader = Callable[..., tuple[Path | None, "GraphicsModel | None"]]


def _parse_failure(
    program_name: str,
    code_name: str,
    dependency: str | None,
    *,
    path: Path,
    source_line: str | None,
) -> ProjectLoadError:
    """The load error for a body that did not parse."""
    if dependency is None:
        return ArtifactLoadError(program_name, f"failed to parse {code_name}", path=path, source_line=source_line)
    return DependencyParseError(
        program_name,
        f"failed to parse dependency {dependency!r}",
        dependency=dependency,
        path=path,
        source_line=source_line,
    )


def _set_origin(basepicture: BasePicture, *, file_name: str, library: str) -> None:
    basepicture.origin_file = file_name
    basepicture.origin_lib = library
    datatypes, moduletypes = unit_declarations(basepicture)
    for moduletype in moduletypes:
        moduletype.origin_file = file_name
        moduletype.origin_lib = library
    for datatype in datatypes:
        datatype.origin_file = file_name
        datatype.origin_lib = library


def _load_graphics(
    debug: Callable[[str], None],
    graphics_path: Path,
    *,
    program_name: str,
    dependency: str | None,
    name: str,
) -> GraphicsModel:
    debug(f"Parsing graphics: {graphics_path}")
    try:
        return parse_graphics_file(graphics_path)
    except (OSError, UnicodeError, GraphicsParseError) as exc:
        if dependency is None:
            raise ArtifactLoadError(
                program_name,
                f"failed to read graphics companion {graphics_path.name} for {name!r}: {exc}",
                path=graphics_path,
            ) from exc
        raise DependencyParseError(
            program_name,
            f"failed to read graphics companion for dependency {dependency!r}",
            dependency=dependency,
            path=graphics_path,
        ) from exc
