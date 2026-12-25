"""Domain model for the SattLine project/artifact layer.

LoadMode, ProgramFormat, the graphics companion model, SattLineProgram, and the
DependencyGraph are pure value types. They carry no I/O or loading logic; the
discovery rules live in :mod:`sattline_parser.project.formats` and the loading
behavior in :mod:`sattline_parser.project.loader`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum, StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from sattline_parser.models.ast_model import (
    BasePicture,
    GraphicsBinding,
    GraphicsPayloadPositionMap,
    SourceSpan,
)
from sattline_parser.models.header import HeaderInfo
from sattline_parser.names import fold_identifier
from sattline_parser.validation.diagnostics import Diagnostic

from .dependencies import DependencyDeclarations, DependencyEntry, DependencyNameProblem
from .errors import ProjectLoadError
from .graphics_paths import GraphicsModuleDependency, GraphicsModulePath
from .identity import ArtifactIdentity, UnitIdentity
from .source_proof import SourceSnapshot

if TYPE_CHECKING:
    from .project import SattLineProject


class LoadMode(Enum):
    """Source-mode selector deciding which artifacts a program resolves to."""

    DRAFT = "draft"
    OFFICIAL = "official"


class FallbackPolicy(StrEnum):
    """How source selection treats the extension of the other artifact family.

    Selection mode (draft or official) names the preferred extension. The
    fallback policy is separate: ``STRICT`` accepts only that family, while
    ``TWO_WAY`` allows either direction to fall back to the other source
    extension when the preferred one is absent.
    """

    STRICT = "strict"
    TWO_WAY = "two-way"


class LoadValidation(StrEnum):
    """Choose scoped validation beyond type-reference binding.

    Every scope checks type references in all loaded files, including unused
    declarations, against each containing file's dependency closure.
    ``INVOKED`` additionally validates each target and the dependency module
    types it invokes transitively. ``FULL`` validates every loaded program.
    ``NONE`` skips those additional checks, not type-reference binding.
    """

    NONE = "none"
    FULL = "full"
    INVOKED = "invoked"


class CacheDisabledReason(StrEnum):
    """Why a project cache is not usable for a load or read-only status.

    ``NOT_CONFIGURED`` means no ``cache_dir`` or injected cache handle was
    supplied; for ``parser_cache_status`` it means ``cache_dir`` was ``None``.
    ``PRIVACY`` means the supplied cache directory or a cache level exists but
    could not be proven private to this user, including wrong owner or mode,
    a writable ancestor, or a rejected link. ``UNAVAILABLE`` means a directory
    or the ``file_ast`` store is missing or not a directory, a directory
    descriptor or platform handle could not be opened, the package fingerprint
    cannot be computed, a cache handle was disabled after construction, or
    injected handles do not provide both enabled caches.
    """

    NOT_CONFIGURED = "not-configured"
    PRIVACY = "privacy"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class CacheInfo:
    """A snapshot of the project-owned caches for one load.

    ``enabled`` is true only when both the lookup cache and the AST cache could
    be established. The counters describe the work this load actually did:
    ``ast_hits`` and ``ast_misses`` count body parses served from or attempted
    against the AST cache, and ``lookup_hits``/``lookup_misses`` count ordered
    discovery resolutions served from or attempted against the lookup cache.
    A load with no cache reports zero counters.
    """

    enabled: bool = False
    disabled_reason: CacheDisabledReason | None = CacheDisabledReason.NOT_CONFIGURED
    ast_hits: int = 0
    ast_misses: int = 0
    lookup_hits: int = 0
    lookup_misses: int = 0


@dataclass(frozen=True, slots=True)
class ProgramFormat:
    """Which artifacts were resolved for a program, and in which mode.

    Extensions describe the artifacts actually found; each is ``None`` when the
    artifact was not present/loaded. ``code`` is always resolved for a program.

    ``mode`` is the artifact family the resolved body belongs to, not the mode
    the caller requested: a draft load that fell back to an ``.x`` body reports
    ``OFFICIAL``, because the body's suffix decides which sidecars and
    companions can pair with it.
    """

    mode: LoadMode
    code_ext: str | None = None
    graphics_ext: str | None = None
    deps_ext: str | None = None
    distribution_ext: str | None = None


@dataclass(frozen=True, slots=True)
class GraphicsMessage:
    """A validation message produced while parsing a graphics companion file."""

    severity: Literal["error", "warning"]
    message: str
    line: int
    column: int
    length: int = 1


@dataclass(frozen=True, slots=True)
class GraphicsHeader:
    """The companion's leading syntax header, when one is present."""

    raw_text: str
    syntax_version: str | None
    timestamp: str | None
    line: int
    column: int


@dataclass(frozen=True, slots=True)
class GraphicsHeaderConsistency:
    """Companion consistency between source and graphics header timestamps."""

    graphics_timestamp: str | None
    source_timestamp: str | None
    consistent: bool | None
    graphics_syntax_version: str | None
    source_syntax_version: str | None
    syntax_consistent: bool | None


@dataclass(frozen=True, slots=True)
class GraphicsRawLine:
    """One source line preserved with its one-based line number and offset."""

    line: int
    column: int
    offset: int
    text: str


@dataclass(frozen=True, slots=True)
class GraphicsRawRecord:
    """Raw record bytes preserved for an unsupported or uncertain structure."""

    record_index: int | None
    family_code: str | None
    start_line: int
    end_line: int
    raw_lines: tuple[GraphicsRawLine, ...]


@dataclass(frozen=True, slots=True)
class GraphicsFieldBinding:
    """A wire binding field read from inside a serialized record.

    The cursor reads the kind, stored value, declared length, and exact
    payload. Conversion of the payload and expected datatype belong to the
    graphics order model; this value keeps the wire fields intact.
    """

    kind: Literal["none", "var", "lit", "expr"]
    written_kind: str
    stored_value: str
    declared_length: int | None
    payload: str | None
    raw_text: str
    line: int
    column: int
    span: SourceSpan
    separator: str | None = None
    payload_bytes: bytes | None = None
    effective_text: str | None = None
    expected_datatype: str | None = None
    parsed_value: object | None = None
    conversion: str | None = None
    normalized_payload: str | None = None
    position_map: GraphicsPayloadPositionMap | None = None

    @property
    def target(self) -> str | None:
        """The normalised payload text naming a binding target."""
        if self.normalized_payload is not None:
            return self.normalized_payload
        return self.payload

    @property
    def original_payload(self) -> str | None:
        """The exact declared payload text, before normalisation or truncation."""
        return self.payload

    @property
    def effective_native_text(self) -> str | None:
        """The payload prefix held by the 100-byte native text buffer."""
        return self.effective_text

    @property
    def binding_target(self) -> str | None:
        """The binding target, kept separate from the original payload."""
        return self.target


@dataclass(frozen=True, slots=True)
class GraphicsCompositeRecord:
    """A serialized graphics record found in a companion file.

    Records are delimited by a family-code line and a trailing ``0`` line.
    ``start_line`` and ``end_line`` are one-based and inclusive.
    """

    record_index: int
    family_code: str
    start_line: int
    end_line: int


@dataclass(frozen=True, slots=True)
class GraphicsHistoryCurve:
    """One HistoryGraph curve with its confirmed bindings and raw remainder."""

    start_line: int
    end_line: int
    ordinal: int
    variable: GraphicsFieldBinding
    journal_node: GraphicsFieldBinding
    journal_name: GraphicsFieldBinding
    journal_tag: GraphicsFieldBinding
    colour_bindings: tuple[GraphicsFieldBinding, ...]
    raw_lines: tuple[GraphicsRawLine, ...]


@dataclass(frozen=True, slots=True)
class GraphicsHistoryGraphRecord:
    """A family 1 HistoryGraph record."""

    record_index: int
    start_line: int
    end_line: int
    enable: GraphicsFieldBinding
    x: float
    y: float
    width: float
    height: float
    graph_header: GraphicsRawLine
    curves: tuple[GraphicsHistoryCurve, ...] = ()
    raw_subrecords: tuple[GraphicsRawRecord, ...] = ()

    @property
    def enable_binding(self) -> GraphicsFieldBinding:
        """The enable field under an explicit binding name."""
        return self.enable


@dataclass(frozen=True, slots=True)
class GraphicsBarSubrecord:
    """One raw bar subrecord, in original order."""

    subtype: int
    start_line: int
    end_line: int
    raw_lines: tuple[GraphicsRawLine, ...]
    belongs_to_bar: int | None = None


@dataclass(frozen=True, slots=True)
class GraphicsBar:
    """One subtype 3 bar and the subtype 4 limits attached to it."""

    bar: GraphicsBarSubrecord
    limits: tuple[GraphicsBarSubrecord, ...] = ()


@dataclass(frozen=True, slots=True)
class GraphicsBarGraphRecord:
    """A family 2 BarGraph record with ordered subrecords."""

    record_index: int
    start_line: int
    end_line: int
    enable: GraphicsFieldBinding
    x: float
    y: float
    width: float
    height: float
    header_lines: tuple[GraphicsRawLine, ...]
    subrecords: tuple[GraphicsBarSubrecord, ...]
    bars: tuple[GraphicsBar, ...] = ()
    orphan_subrecords: tuple[GraphicsBarSubrecord, ...] = ()


@dataclass(frozen=True, slots=True)
class GraphicsAlarmListRecord:
    """A family 4 AlarmList record."""

    record_index: int
    start_line: int
    end_line: int
    x: float
    y: float
    width: float
    height: float
    graphical_attributes: tuple[int, int, int]
    alarm_list_name: str

    @property
    def name(self) -> str:
        """The stored alarm-list name, including an empty or invalid value."""
        return self.alarm_list_name


@dataclass(frozen=True, slots=True)
class GraphicsSelectorEntry:
    """One indexed string entry of a StringSelector."""

    index: int
    value: str
    line: int
    value_line: int


@dataclass(frozen=True, slots=True)
class GraphicsSelectorDuplicate:
    """A duplicate selector index and every stored position it occupies."""

    index: int
    positions: tuple[int, ...]


#: The editor's documented selector entry limit. This is a consumer fact, not
#: a parser resource limit.
GRAPHICS_SELECTOR_EDITOR_LIMIT = 1000


@dataclass(frozen=True, slots=True)
class GraphicsStringSelectorRecord:
    """A family 5 subtype 1 StringSelector record."""

    record_index: int
    start_line: int
    end_line: int
    enable: GraphicsFieldBinding
    x: float
    y: float
    width: float
    height: float
    frame_colour: int
    label: str
    default: str
    label_aux: int
    alignment: Literal["left", "centre", "right"]
    alignment_stored: int
    integer_selector: GraphicsFieldBinding
    display_colour_binding: GraphicsFieldBinding
    entries: tuple[GraphicsSelectorEntry, ...]
    duplicates: tuple[GraphicsSelectorDuplicate, ...] = ()
    raw_lines: tuple[GraphicsRawLine, ...] = ()

    @property
    def duplicate_indexes(self) -> tuple[int, ...]:
        """The duplicated indexes in first-occurrence order."""
        return tuple(duplicate.index for duplicate in self.duplicates)

    @property
    def exceeds_editor_limit(self) -> bool:
        """Whether the entry count is above the editor's separate limit."""
        return len(self.entries) > GRAPHICS_SELECTOR_EDITOR_LIMIT

    @property
    def editor_limit(self) -> int:
        """The editor entry limit as a separate fact."""
        return GRAPHICS_SELECTOR_EDITOR_LIMIT

    def select(self, index: int) -> str:
        """Select the first matching entry, then the separate default."""
        for entry in self.entries:
            if entry.index == index:
                return entry.value
        return self.default


@dataclass(frozen=True, slots=True)
class GraphicsPictureTarget:
    """One literal or bound picture target."""

    representation: Literal["literal", "bound"]
    representation_flag: int
    raw_text: str
    kind: Literal["path", "module_reference", "string_binding", "empty"]
    qualified: bool = False
    qualifier: str | None = None
    extension: str | None = None
    supported_image: bool = False
    binding: GraphicsFieldBinding | None = None
    navigation: GraphicsModulePath | None = None
    module_dependency: GraphicsModuleDependency | None = None

    @property
    def is_bound(self) -> bool:
        """Whether the representation flag marked a dynamic binding."""
        return self.representation == "bound"

    @property
    def is_supported_image(self) -> bool:
        """Whether this is a supported case-insensitive emf/wmf image path."""
        return self.kind == "path" and self.supported_image

    @property
    def is_unsupported_image(self) -> bool:
        """Whether this is a path with an unsupported extension."""
        return self.kind == "path" and not self.supported_image

    @property
    def is_module_reference(self) -> bool:
        """Whether this target names an ordinary or qualified module path."""
        return self.kind == "module_reference"


@dataclass(frozen=True, slots=True)
class GraphicsPictureEntry:
    """One indexed picture entry."""

    index: int
    target: GraphicsPictureTarget
    line: int


@dataclass(frozen=True, slots=True)
class GraphicsPictureTable:
    """Indexed picture entries plus a separate otherwise/default picture."""

    entries: tuple[GraphicsPictureEntry, ...]
    default_picture: GraphicsPictureTarget


@dataclass(frozen=True, slots=True)
class GraphicsPathRow:
    """One path row inside a picture display record.

    ``kind`` distinguishes a variable reference, a variable reference the
    serialized file marked invalid, and a literal asset path.
    """

    record_index: int
    index_token: str
    index_value: int | None
    kind: Literal["variable", "variable_invalid", "literal"]
    raw_text: str
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class GraphicsPictureDisplayRecord:
    """A picture display record and the picture table it carries.

    ``start_line`` and ``end_line`` are one-based and inclusive.
    ``path_row_lines`` lists every one-based entry line before the otherwise
    path; the otherwise path is not a synthetic indexed row.
    """

    record_index: int
    start_line: int
    end_line: int
    path_rows: tuple[GraphicsPathRow, ...]
    path_row_lines: tuple[int, ...] = ()
    enable: GraphicsFieldBinding | None = None
    x: float | None = None
    y: float | None = None
    width: float | None = None
    height: float | None = None
    frame_colour: int | None = None
    integer_index_binding: GraphicsFieldBinding | None = None
    display_colour_binding: GraphicsFieldBinding | None = None
    picture_table: GraphicsPictureTable | None = None
    otherwise_path: str | None = None
    zoom_in: bool | None = None
    zoom_binding: GraphicsFieldBinding | None = None
    keep_shape: bool | None = None
    keep_shape_present: bool = False
    syntax_version: str | None = None
    raw_lines: tuple[GraphicsRawLine, ...] = ()

    @property
    def layer(self) -> int | None:
        """Alias for the single leading colour/layer wire integer."""
        return self.frame_colour

    @property
    def entries(self) -> tuple[GraphicsPictureEntry, ...]:
        """Indexed entries from the picture table, in stored order."""
        return () if self.picture_table is None else self.picture_table.entries

    @property
    def default_picture(self) -> GraphicsPictureTarget | None:
        """The separately stored otherwise path target."""
        return None if self.picture_table is None else self.picture_table.default_picture

    @property
    def module_dependencies(self) -> tuple[GraphicsModuleDependency, ...]:
        """Module navigation dependencies from entries and the otherwise path."""
        targets = [entry.target for entry in self.entries]
        default = self.default_picture
        if default is not None:
            targets.append(default)
        return tuple(target.module_dependency for target in targets if target.module_dependency is not None)


@dataclass(frozen=True, slots=True)
class GraphicsModel:
    """The parsed representation of a program's graphics companion file.

    Holds the bindings, the structural records, and the messages the scanner
    produced. Semantic validation against the program, asset verification, and
    correlation against the code picture live in the consumer layer.
    """

    bindings: tuple[GraphicsBinding, ...] = ()
    #: Regex-scanner candidates that were discovered independently of the
    #: sequential cursor. They are inspection-only: a false match in display
    #: text or a binding after ``position_lost`` never becomes authoritative.
    inspection_bindings: tuple[GraphicsBinding, ...] = ()
    messages: tuple[GraphicsMessage, ...] = ()
    module_dependencies: tuple[GraphicsModuleDependency, ...] = ()
    composite_records: tuple[GraphicsCompositeRecord, ...] = ()
    picture_display_records: tuple[GraphicsPictureDisplayRecord, ...] = ()
    history_graphs: tuple[GraphicsHistoryGraphRecord, ...] = ()
    bar_graphs: tuple[GraphicsBarGraphRecord, ...] = ()
    alarm_lists: tuple[GraphicsAlarmListRecord, ...] = ()
    string_selectors: tuple[GraphicsStringSelectorRecord, ...] = ()
    raw_records: tuple[GraphicsRawRecord, ...] = ()
    header: GraphicsHeader | None = None
    mode: str = "strict"
    position_lost: bool = False
    raw_tail: str | None = None

    @property
    def errors(self) -> tuple[GraphicsMessage, ...]:
        """Messages with ``severity == "error"``, in parse order."""
        return tuple(message for message in self.messages if message.severity == "error")

    @property
    def warnings(self) -> tuple[GraphicsMessage, ...]:
        """Messages with ``severity == "warning"``, in parse order."""
        return tuple(message for message in self.messages if message.severity == "warning")

    @property
    def syntax_version(self) -> str | None:
        """The companion header syntax version, when one was written."""
        return None if self.header is None else self.header.syntax_version

    def header_consistency(self, source: BasePicture | HeaderInfo | None) -> GraphicsHeaderConsistency:
        """Compare companion and source header timestamps as consistency facts."""
        source_info = source if isinstance(source, HeaderInfo) else None if source is None else source.header_info
        graphics_timestamp = None if self.header is None else self.header.timestamp
        graphics_version = None if self.header is None else self.header.syntax_version
        source_timestamp = None if source_info is None else source_info.program_date
        source_version = None if source_info is None else source_info.syntax_version
        timestamp_consistent = (
            None if graphics_timestamp is None or source_timestamp is None else graphics_timestamp == source_timestamp
        )
        syntax_consistent = (
            None if graphics_version is None or source_version is None else graphics_version == source_version
        )
        return GraphicsHeaderConsistency(
            graphics_timestamp=graphics_timestamp,
            source_timestamp=source_timestamp,
            consistent=timestamp_consistent,
            graphics_syntax_version=graphics_version,
            source_syntax_version=source_version,
            syntax_consistent=syntax_consistent,
        )


class SidecarState(StrEnum):
    """What the dependency sidecar looked like for a loaded program.

    A library is a body *and* a sidecar at one prefix, so the three cases are
    distinct: absent (no file), empty (file, no names) and
    present. Conflating absent with empty would silently drop a dependency chain.
    """

    ABSENT = "absent"
    EMPTY = "empty"
    PRESENT = "present"


class LoadDiagnosticKind(StrEnum):
    """Non-fatal project-load findings a consumer may want to act on."""

    SIDECAR_MISSING = "sidecar-missing"
    SIDECAR_ELSEWHERE = "sidecar-elsewhere"
    SIDECAR_EMPTY = "sidecar-empty"
    #: A sidecar sits beside the body but belongs to the other artifact family,
    #: for example a ``.z`` beside a ``.s`` body. It is never paired.
    SIDECAR_FAMILY_MISMATCH = "sidecar-family-mismatch"
    #: Two files or two spellings fold to one project key. The loader keeps the
    #: first resolution, because a casefolded view can hold only one unit there,
    #: and reports the layout as ambiguous instead of dropping a unit silently.
    FOLDED_NAME_COLLISION = "folded-name-collision"
    #: A spelling reached a body the load had already planned, and a dependency
    #: sidecar sits beside that spelling. The body is planned once, so the
    #: declarations in the alias prefix's sidecar are not read; reporting it
    #: explains why a name the sidecar lists is not in the registry.
    ALIAS_DECLARATIONS_UNUSED = "alias-declarations-unused"
    #: A code file directly under a root has a stem the resolver refuses as a
    #: unit name, so it can never load as a unit. The load reports it and carries
    #: on instead of failing on a target it could only refuse.
    SKIPPED_FILE = "skipped-file"
    #: A companion sits beside the body but belongs to the other artifact family,
    #: for example a ``.y`` beside a ``.s`` body. It is never paired, because a
    #: unit belongs to one family and a silent ignore would leave the answer to
    #: ``has_executing_system`` unavailable with no explanation.
    COMPANION_FAMILY_MISMATCH = "companion-family-mismatch"
    #: A source body has no paired graphics companion in strict loading. The
    #: body still loads and its graphics model stays ``None``; the report makes
    #: the missing companion visible without inventing graphics data.
    GRAPHICS_MISSING = "graphics-missing"


@dataclass(frozen=True, slots=True)
class LoadDiagnostic:
    """One non-fatal load finding.

    These are conditions the loader reports and an operator can continue past;
    raising would be stricter than the tool, so they are surfaced instead of
    thrown.
    """

    kind: LoadDiagnosticKind
    program: str
    detail: str
    path: Path | None = None


@dataclass(frozen=True, slots=True)
class TargetLoadResult:
    """The outcome of one target in :meth:`SattLineProject.load_many`.

    Exactly one of ``project`` and ``error`` is set. A successful target owns a
    complete project for its own dependency closure; a failed target reports the
    load error that stopped it. ``target`` is the spelling the caller supplied.
    """

    target: str
    project: SattLineProject | None = None
    error: ProjectLoadError | None = None

    @property
    def ok(self) -> bool:
        """Whether this target loaded completely."""
        return self.project is not None

    @property
    def source_snapshots(self) -> Mapping[Path, SourceSnapshot]:
        """Exact source proof for this target's artifacts, or an empty mapping."""
        return {} if self.project is None else self.project.source_snapshots


class DistributionVersionFamily(StrEnum):
    """The download-value family a distribution header selects.

    ``NAMED_SETTINGS`` uses the named ``Download`` settings;
    ``BOOLEAN`` uses Boolean download values. An unrecognised version keeps
    written values without inventing an effective setting.
    """

    NAMED_SETTINGS = "named-settings"
    BOOLEAN = "boolean"
    UNKNOWN = "unknown"


class DistributionSectionKind(StrEnum):
    """A recognised top-level distribution section keyword."""

    DISTRIBUTION_DATA = "DistributionData"
    SOURCE_CODE_SYSTEMS = "SourceCodeSystems"
    EXECUTING_SYSTEMS = "ExecutingSystems"
    UNKNOWN = "unknown"

    @classmethod
    def from_name(cls, name: str) -> DistributionSectionKind:
        """Recognise a section keyword case-insensitively."""
        folded = name.casefold()
        if folded == "distributiondata":
            return cls.DISTRIBUTION_DATA
        if folded == "sourcecodesystems":
            return cls.SOURCE_CODE_SYSTEMS
        if folded == "executingsystems":
            return cls.EXECUTING_SYSTEMS
        return cls.UNKNOWN


class DistributionTargetRole(StrEnum):
    """Which distribution section a target entry was written in."""

    SOURCE_CODE = "source-code"
    EXECUTING = "executing"
    UNKNOWN = "unknown"


class DistributionSystemKind(StrEnum):
    """A recognised system keyword in one target role."""

    OWNER = "Owner"
    SYSTEM = "System"
    CONTROLLER = "Controller"
    OP_STATION = "OpStation"


class DistributionDownloadSetting(StrEnum):
    """The named download settings used by the named-settings family."""

    SHORT_STOP_RECONFIG = "ShortStopReconfig"
    LOW_MEM_RECONFIG = "LowMemReconfig"
    INIT_DOWNLOAD = "InitDownload"
    NO_DOWNLOAD_SHORT_STOP = "NoDownload_ShortStop"
    NO_DOWNLOAD_LOW_MEM = "NoDownload_LowMem"


class DistributionFactKind(StrEnum):
    """A semantic or consistency fact about a parsed distribution file.

    Facts are observations, not lint findings: a consumer decides whether a
    repeated section, multiple owners, an unrecognised kind, an overlong name,
    or an unknown download value is a problem.
    """

    UNRECOGNISED_SECTION = "unrecognised-section"
    DUPLICATE_SECTION = "duplicate-section"
    UNRECOGNISED_KIND = "unrecognised-kind"
    MULTIPLE_OWNERS = "multiple-owners"
    SYSTEM_NAME_TOO_LONG = "system-name-too-long"
    UNKNOWN_VERSION_FAMILY = "unknown-version-family"
    UNKNOWN_DOWNLOAD_VALUE = "unknown-download-value"


@dataclass(frozen=True, slots=True)
class DistributionScalar:
    """One scalar word or quoted string inside a distribution syntax group."""

    text: str
    quoted: bool
    line: int
    column: int


@dataclass(frozen=True, slots=True)
class DistributionGroup:
    """One ``Name ( item* )`` syntax group, preserving every child item."""

    name: str
    items: tuple[DistributionScalar | DistributionGroup, ...]
    line: int
    column: int


@dataclass(frozen=True, slots=True)
class DistributionSection:
    """One top-level section with its preserved raw syntax and parsed fields."""

    group: DistributionGroup
    kind: DistributionSectionKind
    fields: tuple[tuple[str, str], ...] = ()
    targets: tuple[DistributionTarget, ...] = ()

    @property
    def name(self) -> str:
        """The section keyword exactly as written."""
        return self.group.name

    @property
    def line(self) -> int:
        """One-based line of the section keyword."""
        return self.group.line

    @property
    def column(self) -> int:
        """One-based column of the section keyword."""
        return self.group.column

    @property
    def items(self) -> tuple[DistributionScalar | DistributionGroup, ...]:
        """Every scalar and group child of the section, unchanged."""
        return self.group.items


@dataclass(frozen=True, slots=True)
class DistributionFact:
    """One distribution consistency fact with its source position."""

    kind: DistributionFactKind
    message: str
    line: int
    column: int
    section: str | None = None
    target: str | None = None


@dataclass(frozen=True, slots=True)
class DistributionMessage:
    """A human-readable consistency message derived from one fact."""

    message: str
    line: int
    column: int


@dataclass(frozen=True, slots=True)
class DistributionTarget:
    """One entry of a distribution section: a named target.

    ``kind`` is the section keyword as written (for example ``Controller`` or
    ``OpStation``), ``name`` is the target's ``Name`` string, and
    ``attributes`` holds the trailing ``Keyword Value`` pairs in file order.
    ``section_role`` records whether the entry was written under source-code
    or executing systems. ``effective_download`` and
    ``effective_download_setting`` keep the resolved value separate from the
    written value; omission is marked by ``download_defaulted``.
    """

    kind: str
    name: str
    attributes: tuple[tuple[str, str], ...] = ()
    role: DistributionTargetRole = DistributionTargetRole.UNKNOWN
    line: int = 1
    column: int = 1
    effective_download: str | bool | None = None
    effective_download_setting: DistributionDownloadSetting | None = None
    download_defaulted: bool = False

    @property
    def download(self) -> str | None:
        """The written value of the ``Download`` attribute, when declared."""
        for key, value in self.attributes:
            if key.casefold() == "download":
                return value
        return None

    @property
    def written_download(self) -> str | None:
        """The raw written ``Download`` value, or ``None`` when absent."""
        return self.download

    @property
    def download_present(self) -> bool:
        """Whether a ``Download`` attribute was written for this target."""
        return self.download is not None

    @property
    def recognised_kind(self) -> DistributionSystemKind | None:
        """The recognised kind in this target's section role, or ``None``."""
        folded = self.kind.casefold()
        if self.role is DistributionTargetRole.SOURCE_CODE:
            if folded == "owner":
                return DistributionSystemKind.OWNER
            if folded == "system":
                return DistributionSystemKind.SYSTEM
            return None
        if self.role is DistributionTargetRole.EXECUTING:
            if folded == "controller":
                return DistributionSystemKind.CONTROLLER
            if folded == "opstation":
                return DistributionSystemKind.OP_STATION
            return None
        return None

    @property
    def name_byte_length(self) -> int:
        """The encoded byte length of the system name."""
        try:
            return len(self.name.encode("cp1252"))
        except UnicodeEncodeError:
            return len(self.name.encode("utf-8"))

    @property
    def name_within_limit(self) -> bool:
        """Whether the name fits the 32-byte system-name field."""
        return self.name_byte_length <= 32


@dataclass(frozen=True, slots=True)
class DistributionData:
    """The parsed representation of a program's distribution companion.

    A distribution companion (``.p`` draft, ``.q`` official) records which
    systems the unit is sent to. It is configuration, not proof that the unit is
    running anywhere, and it is not a module type: a program and a library both
    may have one. The model keeps every section and repeated section content,
    all owner declarations, written and effective download values, and
    consistency facts without choosing an owner or applying lint policy.
    """

    version: str
    source_code_systems: tuple[DistributionTarget, ...] = ()
    executing_systems: tuple[DistributionTarget, ...] = ()
    sections: tuple[DistributionSection, ...] = ()
    versions: tuple[str, ...] = ()
    version_family: DistributionVersionFamily = DistributionVersionFamily.UNKNOWN
    owner_declarations: tuple[DistributionTarget, ...] = ()
    facts: tuple[DistributionFact, ...] = ()
    messages: tuple[DistributionMessage, ...] = ()

    def __post_init__(self) -> None:
        if not self.versions and self.version:
            object.__setattr__(self, "versions", (self.version,))

    @property
    def has_executing_system(self) -> bool:
        """Whether at least one executing system is configured."""
        return bool(self.executing_systems)

    @property
    def owners(self) -> tuple[DistributionTarget, ...]:
        """Every owner declaration, in file order."""
        return self.owner_declarations

    @property
    def owner_names(self) -> tuple[str, ...]:
        """The names of every owner declaration, in file order."""
        return tuple(owner.name for owner in self.owner_declarations)

    @property
    def has_multiple_owners(self) -> bool:
        """Whether more than one owner declaration is present."""
        return len(self.owner_declarations) > 1

    @property
    def unknown_sections(self) -> tuple[DistributionSection, ...]:
        """Top-level sections whose keyword is not recognised."""
        return tuple(section for section in self.sections if section.kind is DistributionSectionKind.UNKNOWN)

    @property
    def source_code_system_sections(self) -> tuple[DistributionSection, ...]:
        """Every ``SourceCodeSystems`` section occurrence, in file order."""
        return tuple(
            section for section in self.sections if section.kind is DistributionSectionKind.SOURCE_CODE_SYSTEMS
        )

    @property
    def executing_system_sections(self) -> tuple[DistributionSection, ...]:
        """Every ``ExecutingSystems`` section occurrence, in file order."""
        return tuple(section for section in self.sections if section.kind is DistributionSectionKind.EXECUTING_SYSTEMS)

    @property
    def ambiguities(self) -> tuple[DistributionFact, ...]:
        """Facts that describe an ambiguous owner declaration set."""
        return tuple(fact for fact in self.facts if fact.kind is DistributionFactKind.MULTIPLE_OWNERS)


@dataclass(frozen=True, slots=True)
class SattLineProgram:
    """One loaded source artifact within a project.

    A program is a single ``.x`` or ``.s`` file, not an executable top-level
    program. Loading one target can therefore produce many of these through the
    dependency closure.

    ``name`` is the program identity, ``code`` the parsed SattLine source
    picture, ``graphics`` the parsed companion file (``None`` when absent),
    ``dependencies`` the declared dependency program names, and ``format`` the
    concrete artifact combination this program resolved to. ``dependencies``
    keeps the declared spelling and order. One path order resolves every name,
    so the loader keeps one resolved body per name. ``source_path`` is the
    resolved code file, exposed as provenance for consumer-side diagnostics and
    indexing; the artifact paths themselves remain on ``format`` and are
    otherwise internal to the loader.

    ``library`` is the name of the root directory that resolved the body, and
    ``resolved_base`` is that directory. ``diagnostics`` holds this program's
    validation findings.

    ``distribution_path`` is the resolved distribution companion and
    ``distribution`` its parsed content. Both stay ``None`` when no companion was
    found; a companion that exists but cannot be parsed is a load failure, never
    an empty result.
    """

    name: str
    code: BasePicture
    graphics: GraphicsModel | None = None
    dependencies: tuple[str, ...] = ()
    #: Raw sidecar entries, positions, normalization facts, and effective lookup order.
    dependency_declarations: DependencyDeclarations = field(default_factory=DependencyDeclarations)
    format: ProgramFormat = ProgramFormat(mode=LoadMode.OFFICIAL)
    source_path: Path | None = None
    #: Resolved dependency sidecar, when one was read at the body prefix.
    deps_path: Path | None = None
    #: Whether that sidecar was absent, empty, or carried dependency names.
    sidecar: SidecarState = SidecarState.ABSENT
    #: Root directory name that resolved the body.
    library: str | None = None
    #: Root directory that resolved the body.
    resolved_base: Path | None = None
    #: Resolved distribution companion, when one was read at the body prefix.
    distribution_path: Path | None = None
    #: Parsed distribution companion; ``None`` when there was no companion.
    distribution: DistributionData | None = None
    #: Validation findings for this program, in emission order.
    diagnostics: tuple[Diagnostic, ...] = ()
    #: Deferred validation diagnostics for one unit. The public ``diagnostics``
    #: attribute computes and caches them on first access, so a load can defer
    #: declaration binding until a caller actually reads this unit's findings.
    _diagnostics_loader: Callable[[], tuple[Diagnostic, ...]] | None = field(
        default=None,
        repr=False,
        compare=False,
    )

    def __post_init__(self) -> None:
        if not self.dependency_declarations.entries and self.dependencies:
            object.__setattr__(self, "dependency_declarations", DependencyDeclarations.from_names(self.dependencies))

    def __getattribute__(self, name: str) -> object:
        if name == "diagnostics":
            loader = object.__getattribute__(self, "_diagnostics_loader")
            if loader is not None:
                diagnostics = loader()
                object.__setattr__(self, "diagnostics", diagnostics)
                object.__setattr__(self, "_diagnostics_loader", None)
                return diagnostics
        return object.__getattribute__(self, name)

    def _copy(
        self,
        *,
        code: BasePicture | None = None,
        diagnostics: tuple[Diagnostic, ...] | None = None,
        diagnostics_loader: Callable[[], tuple[Diagnostic, ...]] | None = None,
        keep_loader: bool = False,
    ) -> SattLineProgram:
        """Copy this program without forcing deferred diagnostics when kept."""
        raw_diagnostics = object.__getattribute__(self, "diagnostics")
        if keep_loader:
            loader = object.__getattribute__(self, "_diagnostics_loader")
        elif diagnostics_loader is not None:
            loader = diagnostics_loader
        else:
            loader = None
        return SattLineProgram(
            name=object.__getattribute__(self, "name"),
            code=object.__getattribute__(self, "code") if code is None else code,
            graphics=object.__getattribute__(self, "graphics"),
            dependencies=object.__getattribute__(self, "dependencies"),
            dependency_declarations=object.__getattribute__(self, "dependency_declarations"),
            format=object.__getattribute__(self, "format"),
            source_path=object.__getattribute__(self, "source_path"),
            deps_path=object.__getattribute__(self, "deps_path"),
            sidecar=object.__getattribute__(self, "sidecar"),
            library=object.__getattribute__(self, "library"),
            resolved_base=object.__getattribute__(self, "resolved_base"),
            distribution_path=object.__getattribute__(self, "distribution_path"),
            distribution=object.__getattribute__(self, "distribution"),
            diagnostics=raw_diagnostics if diagnostics is None else diagnostics,
            _diagnostics_loader=loader,
        )

    def with_code(self, code: BasePicture) -> SattLineProgram:
        """Return a copy with *code* replaced, keeping diagnostics deferred."""
        return self._copy(code=code, keep_loader=True)

    def with_appended_diagnostics(self, extra: Sequence[Diagnostic]) -> SattLineProgram:
        """Return a copy with *extra* diagnostics appended after this unit's own."""
        if not extra:
            return self
        loader = object.__getattribute__(self, "_diagnostics_loader")
        appended = tuple(extra)
        if loader is not None:
            current = object.__getattribute__(self, "diagnostics")

            def combined() -> tuple[Diagnostic, ...]:
                return (*loader(), *appended)

            return self._copy(diagnostics=current, diagnostics_loader=combined)
        current = object.__getattribute__(self, "diagnostics")
        return self._copy(diagnostics=(*current, *appended), diagnostics_loader=None)

    @property
    def has_executing_system(self) -> bool | None:
        """Whether the unit declares an executing system.

        ``None`` means the question could not be answered because no distribution
        companion was found. ``False`` means a companion was parsed and its
        executing-system list is empty.
        """
        if self.distribution is None:
            return None
        return self.distribution.has_executing_system

    @property
    def identity(self) -> UnitIdentity:
        """The language identity of this unit, folded by the CP1252 name table.

        ``name`` keeps the display spelling. Compare units with this property,
        never with ``str.casefold()`` on the name.
        """
        return UnitIdentity.of(self.name)

    @property
    def artifact_identity(self) -> ArtifactIdentity | None:
        """The filesystem identity of the loaded body, when its path is known.

        This is the platform's comparison of the resolved path, not a language
        name comparison.
        """
        return None if self.source_path is None else ArtifactIdentity.of(self.source_path)


@dataclass(frozen=True, slots=True)
class DependencyGraph:
    """Resolved dependency edges between loaded programs.

    ``nodes`` and the edge endpoints are view keys: the program name casefolded,
    except the units of a shared casefold key, which use their language identity
    instead. Each method resolves a name by its exact node key first, then by the
    casefolded spelling, then by the language identity, so ``STRASSE`` reaches
    the unit keyed by that identity rather than a same-key unit.
    """

    nodes: tuple[str, ...] = ()
    edges: tuple[tuple[str, str], ...] = ()

    def _node(self, name: str) -> str:
        """The node key *name* designates, or its folded spelling when unknown."""
        if name in self.nodes:
            return name
        key = name.casefold()
        if key in self.nodes:
            return key
        identity = fold_identifier(name)
        for node in self.nodes:
            if fold_identifier(node) == identity:
                return node
        return key

    def dependencies_of(self, name: str) -> tuple[str, ...]:
        """Direct dependencies (outgoing edges) of ``name``, in graph order."""
        key = self._node(name)
        return tuple(dependency for dependent, dependency in self.edges if dependent == key)

    def dependents_of(self, name: str) -> tuple[str, ...]:
        """Direct dependents (incoming edges) of ``name``, in graph order."""
        key = self._node(name)
        return tuple(dependent for dependent, dependency in self.edges if dependency == key)


__all__ = [
    "GRAPHICS_SELECTOR_EDITOR_LIMIT",
    "CacheDisabledReason",
    "CacheInfo",
    "DependencyDeclarations",
    "DependencyEntry",
    "DependencyGraph",
    "DependencyNameProblem",
    "DistributionData",
    "DistributionDownloadSetting",
    "DistributionFact",
    "DistributionFactKind",
    "DistributionGroup",
    "DistributionMessage",
    "DistributionScalar",
    "DistributionSection",
    "DistributionSectionKind",
    "DistributionSystemKind",
    "DistributionTarget",
    "DistributionTargetRole",
    "DistributionVersionFamily",
    "FallbackPolicy",
    "GraphicsAlarmListRecord",
    "GraphicsBar",
    "GraphicsBarGraphRecord",
    "GraphicsBarSubrecord",
    "GraphicsBinding",
    "GraphicsCompositeRecord",
    "GraphicsFieldBinding",
    "GraphicsHeader",
    "GraphicsHeaderConsistency",
    "GraphicsHistoryCurve",
    "GraphicsHistoryGraphRecord",
    "GraphicsMessage",
    "GraphicsModel",
    "GraphicsPathRow",
    "GraphicsPictureDisplayRecord",
    "GraphicsPictureEntry",
    "GraphicsPictureTable",
    "GraphicsPictureTarget",
    "GraphicsRawLine",
    "GraphicsRawRecord",
    "GraphicsSelectorDuplicate",
    "GraphicsSelectorEntry",
    "GraphicsStringSelectorRecord",
    "LoadDiagnostic",
    "LoadDiagnosticKind",
    "LoadMode",
    "LoadValidation",
    "ProgramFormat",
    "SattLineProgram",
    "SidecarState",
    "TargetLoadResult",
]
