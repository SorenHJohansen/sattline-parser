"""Journal and event semantic facts derived from resolved calls.

The facts connect selected builtin signatures to resolved records, storage
offsets, aliases, and call sites. They describe reads, writes, registrations,
containment, resolutions, and constraints. They are observations, never
findings or severity verdicts.

The builder takes the resolved call sites and definitions the project index
already owns. It performs no second resolution of definitions or types and
keeps no process-global cache.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Final, overload

from sattline_parser.builtins.records import BUILTIN_RECORD_SPECS
from sattline_parser.models._ast_model_support import InitValue
from sattline_parser.models.ast_model import (
    BasePicture,
    FloatLiteral,
    FrameModule,
    InteractObject,
    IntLiteral,
    ModuleCode,
    ModuleTypeDef,
    ModuleTypeInstance,
    ScalarDatatype,
    SingleModule,
    SourceSpan,
)
from sattline_parser.models.expressions import (
    Assignment,
    BinOp,
    BoolOp,
    CodeComment,
    Compare,
    FuncCall,
    FuncCallStmt,
    IfStmt,
    NotOp,
    TernaryOp,
    UnaryOp,
    VarRef,
)
from sattline_parser.models.interactor_properties import typed_interactor_properties
from sattline_parser.models.walk import iter_child_nodes, walk
from sattline_parser.names import fold_identifier
from sattline_parser.validation.mapping_storage import (
    FieldPath,
    ResolvedVariableStorage,
    StorageIdentity,
    resolve_variable_storage,
)
from sattline_parser.validation.symbols import Scope
from sattline_parser.validation.type_graph import RecordDef, TypeGraph
from sattline_parser.validation.typing import (
    format_datatype,
    is_string_simple_type,
    normalize_builtin_datatype,
)

from .introspection import CallArgumentFact, ResolvedCall, ResolvedDefinition, SymbolKind

__all__ = [
    "EVENT_CONDITION_NAME_LIMIT_BYTES",
    "EVENT_PENDING_TIME_FILTER_STATUS",
    "EVENT_QUEUE_OUTPUT_LAYOUT",
    "EVENT_TIME_FILTER_LIMIT_SECONDS",
    "EVENT_TIME_FILTER_PENDING_STATUS",
    "EVENT_TIME_FILTER_PENDING_STATUS_MEANING",
    "JOURNAL_DICTIONARY_TAG",
    "JOURNAL_TAG_KEY_BYTES",
    "EventConditionNameFact",
    "EventConstraintKind",
    "EventConstraintOutcome",
    "EventDefinitionFact",
    "EventFacts",
    "EventFailureFact",
    "EventFailureKind",
    "EventGroupPresence",
    "EventHiddenVariableAccess",
    "EventMissingBehavior",
    "EventNameIssue",
    "EventObjectCallFact",
    "EventObjectOperation",
    "EventPendingTimeFilterMeaning",
    "EventPendingTimeFilterStatusFact",
    "EventPropertyRole",
    "EventQueueLayoutComponent",
    "EventQueueOutputLayoutFact",
    "EventRegistrationFact",
    "EventTimeFilterStatusEffectFact",
    "EventTriggerAction",
    "EventTriggerFact",
    "EventValueConstraintFact",
    "EventVariableAccessKind",
    "EventVariableRegistration",
    "EventVariableRole",
    "InteractorEventPropertiesFact",
    "InteractorEventPropertyFact",
    "JournalAction",
    "JournalActionFact",
    "JournalAssociation",
    "JournalAssociationStatus",
    "JournalCallLayoutFact",
    "JournalChannelEffectFact",
    "JournalChannelOperation",
    "JournalDictionaryTagReason",
    "JournalEffectFact",
    "JournalEffectKind",
    "JournalFacts",
    "JournalFilteredReadFact",
    "JournalIdentity",
    "JournalLayoutComparisonFact",
    "JournalLayoutCompatibility",
    "JournalLayoutComponent",
    "JournalLayoutMismatch",
    "JournalLayoutRole",
    "JournalLayoutStatus",
    "JournalRecordLayout",
    "JournalTag",
    "JournalTagFact",
    "JournalTagIndexClassification",
    "JournalTagIndexFact",
    "JournalTagIndexState",
    "SemanticCallRelationship",
    "SemanticCallSite",
    "SemanticFacts",
    "SemanticRelationshipKind",
    "SemanticUnitContext",
    "build_semantic_facts",
    "classify_event_condition_name",
    "classify_journal_tag_index",
    "compare_journal_layouts",
    "event_condition_name_fact",
    "journal_tag_identity",
]

#: Journal tags are compared as a space-padded 32-byte key, case-sensitively.
JOURNAL_TAG_KEY_BYTES: Final[int] = 32
#: The reserved dictionary tag is a distinct journal action.
JOURNAL_DICTIONARY_TAG: Final[str] = "Dictionary"
#: Event condition names are limited to 30 encoded bytes.
EVENT_CONDITION_NAME_LIMIT_BYTES: Final[int] = 30
#: Event time filter range and pending status fact.
EVENT_TIME_FILTER_LIMIT_SECONDS: Final[int] = 3600
EVENT_TIME_FILTER_PENDING_STATUS: Final[int] = 700
EVENT_TIME_FILTER_PENDING_STATUS_MEANING: Final[str] = "pending-time-filter"

_JOURNAL_TARGETS: Final[frozenset[str]] = frozenset(
    {
        "abortlistjournal",
        "closejournalchannel",
        "copyjournal",
        "createjournal",
        "deletejournal",
        "deletejournalentries",
        "initializejournal",
        "initlistjournal",
        "initlistjournalfilt",
        "listjournal",
        "openjournalchannel",
        "readjournalentryfilt",
        "readnextjournalentry",
        "renamejournal",
        "securejournal",
        "writejournalentry",
        "writejousingleentry",
    }
)
_EVENT_TARGETS: Final[frozenset[str]] = frozenset(
    {
        "cleareventmgrlist",
        "createeventmgrlist",
        "defineeventcondition",
        "defineeventinteract",
        "defineeventmgrqueue",
        "eventacknowledge",
        "eventcancelinhibit",
        "eventconditionchange",
        "eventinhibit",
        "eventmgrliststatus",
        "eventsubscription",
        "filleventmgrqueue",
        "formateventtext",
        "geteventdata",
        "geteventdata2",
        "geteventfromqueue",
        "geteventhandlersize",
        "geteventsubscrstatus",
        "getfirsteventmgrlist",
        "getfirsteventmgrque",
        "getschedevent",
        "initeventmgrcursor",
        "readeventmgrlist",
        "refreventmgrlist",
        "reseteventdelay",
        "setlineinteract",
        "triggerevent",
        "updateeventlist",
        "updateeventmgrlist",
    }
)


class SemanticRelationshipKind(StrEnum):
    """The semantic relationship a call fact states."""

    READ = "read"
    WRITE = "write"
    REGISTRATION = "registration"
    CONTAINMENT = "containment"
    RESOLUTION = "resolution"
    CONSTRAINT = "constraint"


@dataclass(frozen=True, slots=True)
class SemanticCallRelationship:
    """One call-centric semantic relationship."""

    call: ResolvedCall
    domain: str
    kind: SemanticRelationshipKind
    operation: str
    subject: str | None = None
    argument_position: int | None = None
    target_key: str | None = None
    storage: StorageIdentity | None = None
    field_offset: FieldPath = field(default_factory=FieldPath)
    related_keys: tuple[str, ...] = ()
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class SemanticUnitContext:
    """The per-unit facts the builder needs from the project index."""

    owner: str
    program: str
    file: str | None
    library: str | None
    source: str
    type_graph: TypeGraph
    program_code: BasePicture


@dataclass(frozen=True, slots=True)
class SemanticCallSite:
    """One resolved call with its raw arguments and lexical scope."""

    call: ResolvedCall
    arguments: tuple[object, ...]
    scope: Scope | None
    type_graph: TypeGraph
    program_code: BasePicture


class JournalLayoutStatus(StrEnum):
    """Whether two journal record layouts are positionally compatible."""

    COMPATIBLE = "compatible"
    INCOMPATIBLE = "incompatible"
    UNRESOLVED = "unresolved"


class JournalLayoutMismatch(StrEnum):
    """The first positional layout mismatch, or ``NONE``."""

    NONE = "none"
    COUNT = "count"
    TYPE = "type"
    UNRESOLVED = "unresolved"


class JournalLayoutRole(StrEnum):
    """Which journal call argument a resolved record layout describes."""

    WRITE_ENTRY = "write-entry"
    READ_DESTINATION = "read-destination"
    FILTERED_DESTINATION = "filtered-destination"


@dataclass(frozen=True, slots=True)
class JournalLayoutComponent:
    """One ordered scalar component and its resolved datatype by position."""

    position: int
    name: str | None
    datatype: str
    definition_key: str | None = None
    field_offset: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class JournalRecordLayout:
    """Ordered scalar components of one resolved journal record."""

    record_name: str | None
    definition_key: str | None
    components: tuple[JournalLayoutComponent, ...]
    complete: bool = True


@dataclass(frozen=True, slots=True)
class JournalLayoutCompatibility:
    """Positional compatibility between two resolved journal record layouts."""

    left: JournalRecordLayout
    right: JournalRecordLayout
    status: JournalLayoutStatus
    mismatch: JournalLayoutMismatch
    mismatch_positions: tuple[int, ...] = ()

    @property
    def compatible(self) -> bool | None:
        """True when compatible, False when incompatible, None when unresolved."""
        if self.status is JournalLayoutStatus.COMPATIBLE:
            return True
        if self.status is JournalLayoutStatus.INCOMPATIBLE:
            return False
        return None


@dataclass(frozen=True, slots=True)
class JournalTag:
    """Case-sensitive journal tag identity with a 32-byte padded key."""

    text: str
    encoded: bytes
    key: bytes
    byte_length: int
    beyond_limit: bool
    case_sensitive: bool = True

    def matches(self, other: JournalTag) -> bool:
        """Compare two tags case-sensitively by their padded key."""
        return self.key == other.key


@dataclass(frozen=True, slots=True)
class JournalIdentity:
    """Resolved journal identity components for one journal call.

    A call reaches its journal through a ``JournalChannel`` variable, through
    explicit ``JournalNode`` / ``Jname`` arguments, or through both. Each
    component is kept separately so comparison never equates one selector
    kind with another by guessing.
    """

    channel_storage: StorageIdentity | None = None
    channel_reference_key: str | None = None
    journal_node: str | None = None
    journal_name: str | None = None

    @property
    def has_journal_name(self) -> bool:
        """Whether both explicit journal-name components are resolved."""
        return self.journal_node is not None and self.journal_name is not None

    @property
    def known(self) -> bool:
        """Whether any selector kind was resolved to a value."""
        return self.channel_storage is not None or self.has_journal_name


class JournalAssociationStatus(StrEnum):
    """Whether two journal calls are known to address the same journal."""

    SAME = "same-journal"
    DIFFERENT = "different-journal"
    UNRESOLVED = "unresolved"


@dataclass(frozen=True, slots=True)
class JournalAssociation:
    """Resolved journal identity association between a write and a read call."""

    status: JournalAssociationStatus
    write_journal: JournalIdentity = field(default_factory=JournalIdentity)
    read_journal: JournalIdentity = field(default_factory=JournalIdentity)
    tag: JournalTag | None = None

    @property
    def same_journal(self) -> bool | None:
        """True when same, False when different, None when unresolved."""
        if self.status is JournalAssociationStatus.SAME:
            return True
        if self.status is JournalAssociationStatus.DIFFERENT:
            return False
        return None


@dataclass(frozen=True, slots=True)
class JournalCallLayoutFact:
    """The resolved layout of one journal call record argument."""

    call: ResolvedCall
    argument_position: int
    parameter: str
    role: JournalLayoutRole
    layout: JournalRecordLayout
    journal: JournalIdentity = field(default_factory=JournalIdentity)


def _unresolved_journal_association() -> JournalAssociation:
    return JournalAssociation(status=JournalAssociationStatus.UNRESOLVED)


@dataclass(frozen=True, slots=True)
class JournalLayoutComparisonFact:
    """Layout compatibility between a write call and a read destination call."""

    write_call: ResolvedCall
    read_call: ResolvedCall
    write_argument_position: int
    read_argument_position: int
    tag: JournalTag | None
    compatibility: JournalLayoutCompatibility
    association: JournalAssociation = field(default_factory=_unresolved_journal_association)


@dataclass(frozen=True, slots=True)
class JournalTagFact:
    """Journal tag identity observed at a journal call."""

    call: ResolvedCall
    argument_position: int
    parameter: str
    written: str | None
    tag: JournalTag | None


class JournalTagIndexState(StrEnum):
    """The observed state of a journal write TagIndex argument."""

    INITIAL_NEGATIVE_ONE = "initial-negative-one"
    ZERO = "zero"
    POSITIVE = "positive"
    BELOW_NEGATIVE_ONE = "below-negative-one"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class JournalTagIndexClassification:
    """The pure TagIndex state classification without a call site."""

    state: JournalTagIndexState
    uses_name_lookup: bool | None
    bypasses_name_lookup: bool | None
    success_may_update_argument: bool | None


@dataclass(frozen=True, slots=True)
class JournalTagIndexFact:
    """Tag-index state and name-lookup facts for one journal write call."""

    call: ResolvedCall
    argument_position: int
    parameter: str
    written: str | None
    value: int | None
    state: JournalTagIndexState
    uses_name_lookup: bool | None
    bypasses_name_lookup: bool | None
    success_may_update_argument: bool | None
    argument_key: str | None = None
    storage: StorageIdentity | None = None
    index_exposed: bool = True


@dataclass(frozen=True, slots=True)
class JournalFilteredReadFact:
    """Containment and effect facts for one filtered journal read."""

    call: ResolvedCall
    channel_argument_position: int
    destination_argument_position: int
    key_argument_position: int
    enable_key_argument_position: int
    status_argument_position: int
    destination_reference_key: str | None
    key_reference_key: str | None
    destination_storage: StorageIdentity | None
    key_storage: StorageIdentity | None
    destination_field_offset: FieldPath
    key_field_offset: FieldPath
    key_contained_in_destination: bool | None
    key_offset_within_destination: tuple[str, ...] | None
    destination_key_read_before_replace: bool = True
    destination_replaced: bool = True
    status_written_on_failure: bool = True


class JournalChannelOperation(StrEnum):
    """Confirmed journal channel operation families."""

    OPEN = "open"
    WRITE = "write"
    READ = "read"
    CLOSE = "close"


@dataclass(frozen=True, slots=True)
class JournalChannelEffectFact:
    """Separate channel-status and explicit-status effects for a channel call."""

    call: ResolvedCall
    operation: JournalChannelOperation
    channel_argument_position: int
    channel_parameter: str
    channel_declared_direction: str | None
    channel_reference_key: str | None
    channel_storage: StorageIdentity | None
    channel_status_written: bool
    channel_status_field_offset: FieldPath
    channel_status_field_index: int | None
    channel_status_storage: StorageIdentity | None
    channel_status_via_input_declared_argument: bool
    explicit_status_argument_position: int | None
    explicit_status_reference_key: str | None
    explicit_status_storage: StorageIdentity | None
    explicit_status_written: bool
    explicit_status_written_on_failure: bool


class JournalEffectKind(StrEnum):
    """Kinds of journal argument effects."""

    READ = "read"
    WRITE = "write"
    UPDATE = "update"
    STATUS_WRITE = "status-write"
    CHANNEL_STATUS_WRITE = "channel-status-write"


@dataclass(frozen=True, slots=True)
class JournalEffectFact:
    """One ordered read, write, update, or status effect."""

    call: ResolvedCall
    kind: JournalEffectKind
    parameter: str | None = None
    argument_position: int | None = None
    target_key: str | None = None
    storage: StorageIdentity | None = None
    field_offset: FieldPath = field(default_factory=FieldPath)
    on_failure: bool = False
    on_success_only: bool = False
    before_argument_position: int | None = None
    record_field: str | None = None
    detail: str | None = None


class JournalAction(StrEnum):
    """The journal call action, including distinct dictionary-tag actions."""

    OPEN = "open"
    CLOSE = "close"
    WRITE = "write"
    READ = "read"
    FILTERED_READ = "filtered-read"
    DICTIONARY_READ = "dictionary-read"
    DICTIONARY_WRITE = "dictionary-write"


class JournalDictionaryTagReason(StrEnum):
    """Why a dictionary tag action is supported or rejected."""

    SUPPORTED_STRING_DESTINATION = "supported-string-destination"
    NON_STRING_DESTINATION = "non-string-destination"
    ORDINARY_WRITE_REJECTS_DICTIONARY_TAG = "ordinary-write-rejects-dictionary-tag"
    UNKNOWN_DESTINATION = "unknown-destination"


@dataclass(frozen=True, slots=True)
class JournalActionFact:
    """The action a journal read or write call performs, including dictionary tags."""

    call: ResolvedCall
    action: JournalAction
    tag: JournalTag | None
    tag_argument_position: int | None
    destination_argument_position: int | None
    destination_datatype: str | None
    destination_is_string: bool | None
    supported: bool | None
    rejection_reason: JournalDictionaryTagReason | None
    dictionary_tag: bool


@dataclass(frozen=True, slots=True)
class JournalFacts:
    """All journal semantic facts in project order."""

    layouts: tuple[JournalCallLayoutFact, ...] = ()
    layout_comparisons: tuple[JournalLayoutComparisonFact, ...] = ()
    tags: tuple[JournalTagFact, ...] = ()
    tag_indices: tuple[JournalTagIndexFact, ...] = ()
    filtered_reads: tuple[JournalFilteredReadFact, ...] = ()
    channel_effects: tuple[JournalChannelEffectFact, ...] = ()
    actions: tuple[JournalActionFact, ...] = ()
    effects: tuple[JournalEffectFact, ...] = ()

    def tag_index_uses_for(self, argument_key: str) -> tuple[JournalTagIndexFact, ...]:
        """Tag-index facts that share one argument declaration key."""
        return tuple(fact for fact in self.tag_indices if fact.argument_key == argument_key)


class EventNameIssue(StrEnum):
    """A condition-name syntax or length issue observed as a fact."""

    EMPTY = "empty"
    INVALID_FIRST_CHARACTER = "invalid-first-character"
    INVALID_CHARACTER = "invalid-character"
    TOO_LONG = "too-long"


@dataclass(frozen=True, slots=True)
class EventConditionNameFact:
    """Event condition-name syntax, case, and byte-length facts."""

    name: str | None
    identifier_valid: bool | None
    first_character_allowed: bool | None
    invalid_characters: tuple[str, ...]
    byte_length: int | None
    within_length_limit: bool | None
    exceeds_length_limit: bool
    length_limit_bytes: int = EVENT_CONDITION_NAME_LIMIT_BYTES
    comparison_case_sensitive: bool = True
    issues: tuple[EventNameIssue, ...] = ()
    call: ResolvedCall | None = None
    argument_position: int | None = None
    parameter: str | None = None
    written: str | None = None


class EventFailureKind(StrEnum):
    """Confirmed failure outcomes for event calls."""

    INVALID_CONDITION_NAME = "invalid-condition-name"
    CONDITION_NAME_TOO_LONG = "condition-name-too-long"
    INVALID_TIME_FILTER = "invalid-time-filter"
    INVALID_EVENT_TYPE = "invalid-event-type"
    INVALID_TRIGGER_ACTION = "invalid-trigger-action"
    DYNAMIC_EVENT_TYPE_NOT_ALLOWED = "dynamic-event-type-not-allowed"
    DUPLICATE_REGISTERED_NAME = "duplicate-registered-name"


@dataclass(frozen=True, slots=True)
class EventFailureFact:
    """One confirmed failure outcome, separate from the input fact."""

    call: ResolvedCall
    kind: EventFailureKind
    parameter: str | None
    argument_position: int | None
    value: InitValue | None = None
    duplicate_of: ResolvedCall | None = None
    detail: str | None = None


class EventVariableRole(StrEnum):
    """Variables registered by an event definition."""

    MONITORED = "monitored"
    OLD_MONITORED = "old-monitored"
    STATE = "state"
    TRANSITION_TIME = "transition-time"
    TEXT = "text"
    OBJECT = "object"


class EventVariableAccessKind(StrEnum):
    """How a later event-object call touches a registered variable."""

    READ = "read"
    UPDATE = "update"


@dataclass(frozen=True, slots=True)
class EventVariableRegistration:
    """One variable reference registered by an event definition."""

    role: EventVariableRole
    argument_position: int
    parameter: str
    written: str | None
    reference_key: str | None
    storage: StorageIdentity | None
    field_offset: FieldPath
    datatype: str | None
    const: bool
    state: bool | None
    writable: bool
    alias_depth: int = 0


@dataclass(frozen=True, slots=True)
class EventDefinitionFact:
    """One event condition registration and its variable relationships."""

    call: ResolvedCall
    condition_name: EventConditionNameFact
    event_object_reference_key: str | None
    event_object_storage: StorageIdentity | None
    variables: tuple[EventVariableRegistration, ...]

    def variable(self, role: EventVariableRole) -> EventVariableRegistration | None:
        """The first registration for *role*, when present."""
        for variable in self.variables:
            if variable.role is role:
                return variable
        return None


@dataclass(frozen=True, slots=True)
class EventRegistrationFact:
    """Case-sensitive event registration identity and duplicate fact."""

    call: ResolvedCall
    name: str | None
    registration_key: str | None
    condition_name: EventConditionNameFact
    duplicate: bool
    first_call: ResolvedCall | None


class EventConstraintKind(StrEnum):
    """Event input constraints with confirmed range or clamping behavior."""

    CLASS = "class"
    SEVERITY = "severity"
    TIME_FILTER = "time-filter"
    EVENT_TYPE = "event-type"
    INITIAL_STATE = "initial-state"


class EventConstraintOutcome(StrEnum):
    """How a confirmed constraint treated one input value."""

    ACCEPTED = "accepted"
    CLAMPED = "clamped"
    COERCED = "coerced"
    INVALID = "invalid"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class EventValueConstraintFact:
    """One event input value and its effective constrained value."""

    call: ResolvedCall
    kind: EventConstraintKind
    parameter: str
    argument_position: int
    written: str | None
    raw_value: int | None
    effective_value: int | None
    minimum: int | None
    maximum: int | None
    outcome: EventConstraintOutcome
    clamped: bool | None = None
    coerced: bool | None = None
    unit: str | None = None
    converted_value: int | None = None
    converted_unit: str | None = None


class EventTriggerAction(StrEnum):
    """Confirmed trigger event actions."""

    ACTIVATE_CREATE = "activate-create"
    DEACTIVATE = "deactivate"
    ACKNOWLEDGE = "acknowledge"
    INVALID = "invalid"


class EventMissingBehavior(StrEnum):
    """What a trigger action does when the named event is missing."""

    CREATE = "create"
    NO_ERROR = "no-error"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class EventTriggerFact:
    """Trigger action and event-type constraints for one TriggerEvent call."""

    call: ResolvedCall
    action: EventTriggerAction
    action_raw: int | None
    action_argument_position: int
    action_valid: bool | None
    event_type_raw: int | None
    event_type_argument_position: int
    event_type_valid: bool | None
    dynamic_creation_event_type_allowed: bool | None
    missing_event_behavior: EventMissingBehavior
    missing_event_allowed_without_error: bool | None
    failure: EventFailureKind | None


@dataclass(frozen=True, slots=True)
class EventHiddenVariableAccess:
    """A registered variable read or updated through an event object."""

    role: EventVariableRole
    access: EventVariableAccessKind
    target_key: str | None
    storage: StorageIdentity | None
    field_offset: FieldPath
    named_in_arguments: bool = False


class EventObjectOperation(StrEnum):
    """Later calls linked through a registered event object."""

    CONDITION_CHANGE = "condition-change"
    RESET_DELAY = "reset-delay"


@dataclass(frozen=True, slots=True)
class EventObjectCallFact:
    """A later event-object call linked to its definition and hidden variables."""

    call: ResolvedCall
    operation: EventObjectOperation
    event_object_reference_key: str | None
    event_object_storage: StorageIdentity | None
    definition_call: ResolvedCall | None
    definition_name: str | None
    accesses: tuple[EventHiddenVariableAccess, ...]


class EventPendingTimeFilterMeaning(StrEnum):
    """Meaning named for the pending time-filter status code."""

    PENDING_TIME_FILTER = EVENT_TIME_FILTER_PENDING_STATUS_MEANING


@dataclass(frozen=True, slots=True)
class EventPendingTimeFilterStatusFact:
    """The pending time-filter status and its named meaning."""

    status_code: int
    meaning: EventPendingTimeFilterMeaning
    description: str


@dataclass(frozen=True, slots=True)
class EventTimeFilterStatusEffectFact:
    """A call whose status output can carry the pending time-filter fact."""

    call: ResolvedCall
    operation: str
    status_argument_position: int | None
    status: EventPendingTimeFilterStatusFact


class EventGroupPresence(StrEnum):
    """Whether an interactor has none, some, or all event properties."""

    NONE = "none"
    PARTIAL = "partial"
    COMPLETE = "complete"


class EventPropertyRole(StrEnum):
    """Interactor event property roles in native order."""

    TEXT = "text"
    TAG = "tag"
    SEVERITY = "severity"
    CLASS = "class"


@dataclass(frozen=True, slots=True)
class InteractorEventPropertyFact:
    """One typed interactor event property value."""

    role: EventPropertyRole
    name: str
    datatype: str | None
    value: InitValue | None
    value_kind: str
    written: str | None
    span: SourceSpan | None


@dataclass(frozen=True, slots=True)
class InteractorEventPropertiesFact:
    """The event property group of one interactor object."""

    owner: str
    program: str
    source: str
    file: str | None
    library: str | None
    module_path: tuple[str, ...]
    interact_type: str
    span: SourceSpan | None
    presence: EventGroupPresence
    properties: tuple[InteractorEventPropertyFact, ...]
    missing_roles: tuple[EventPropertyRole, ...]

    @property
    def has_event_group(self) -> bool:
        """True when at least one event property is present."""
        return self.presence is not EventGroupPresence.NONE


@dataclass(frozen=True, slots=True)
class EventQueueLayoutComponent:
    """One positional component of the event queue output record."""

    position: int
    name: str
    datatype: str
    record_field: str
    time_component: str | None = None


@dataclass(frozen=True, slots=True)
class EventQueueOutputLayoutFact:
    """The positional event-queue output layout and separate overflow output."""

    call: ResolvedCall | None
    function_name: str
    queue_argument_position: int
    element_argument_position: int
    overflow_argument_position: int
    status_argument_position: int
    record_name: str
    components: tuple[EventQueueLayoutComponent, ...]
    overflow_name: str
    overflow_datatype: str


@dataclass(frozen=True, slots=True)
class EventFacts:
    """All event semantic facts in project order."""

    names: tuple[EventConditionNameFact, ...] = ()
    registrations: tuple[EventRegistrationFact, ...] = ()
    definitions: tuple[EventDefinitionFact, ...] = ()
    constraints: tuple[EventValueConstraintFact, ...] = ()
    triggers: tuple[EventTriggerFact, ...] = ()
    object_calls: tuple[EventObjectCallFact, ...] = ()
    failures: tuple[EventFailureFact, ...] = ()
    pending_time_filter_status: EventPendingTimeFilterStatusFact = field(
        default_factory=lambda: EVENT_PENDING_TIME_FILTER_STATUS
    )
    time_filter_status_effects: tuple[EventTimeFilterStatusEffectFact, ...] = ()
    interactor_properties: tuple[InteractorEventPropertiesFact, ...] = ()
    queue_layout: EventQueueOutputLayoutFact = field(default_factory=lambda: EVENT_QUEUE_OUTPUT_LAYOUT)
    queue_outputs: tuple[EventQueueOutputLayoutFact, ...] = ()

    @property
    def duplicate_failures(self) -> tuple[EventFailureFact, ...]:
        """Failure facts for duplicate registered names, kept separate."""
        return tuple(failure for failure in self.failures if failure.kind is EventFailureKind.DUPLICATE_REGISTERED_NAME)

    @property
    def input_failures(self) -> tuple[EventFailureFact, ...]:
        """Failure facts for invalid inputs, excluding duplicate registrations."""
        return tuple(
            failure for failure in self.failures if failure.kind is not EventFailureKind.DUPLICATE_REGISTERED_NAME
        )


@dataclass(frozen=True, slots=True)
class SemanticFacts:
    """Journal and event facts plus their flattened call relationships."""

    journal: JournalFacts = field(default_factory=JournalFacts)
    event: EventFacts = field(default_factory=EventFacts)
    relationships: tuple[SemanticCallRelationship, ...] = ()
    instance_calls: tuple[ResolvedCall, ...] = ()

    @property
    def call_relationships(self) -> tuple[SemanticCallRelationship, ...]:
        """All call relationships."""
        return self.relationships


EVENT_PENDING_TIME_FILTER_STATUS: Final[EventPendingTimeFilterStatusFact] = EventPendingTimeFilterStatusFact(
    status_code=EVENT_TIME_FILTER_PENDING_STATUS,
    meaning=EventPendingTimeFilterMeaning.PENDING_TIME_FILTER,
    description="the event condition change is pending a time filter",
)


def journal_tag_identity(text: str) -> JournalTag:
    """Build the case-sensitive, 32-byte space-padded journal tag identity."""
    try:
        encoded = text.encode("cp1252")
    except UnicodeEncodeError:
        encoded = text.encode("utf-8")
    padded = encoded[:JOURNAL_TAG_KEY_BYTES].ljust(JOURNAL_TAG_KEY_BYTES, b" ")
    return JournalTag(
        text=text,
        encoded=encoded,
        key=padded,
        byte_length=len(encoded),
        beyond_limit=len(encoded) > JOURNAL_TAG_KEY_BYTES,
    )


def classify_journal_tag_index(value: int | None) -> JournalTagIndexClassification:
    """Classify one TagIndex value without a call site."""
    if value is None:
        return JournalTagIndexClassification(
            state=JournalTagIndexState.UNKNOWN,
            uses_name_lookup=None,
            bypasses_name_lookup=None,
            success_may_update_argument=None,
        )
    if value == -1:
        return JournalTagIndexClassification(
            state=JournalTagIndexState.INITIAL_NEGATIVE_ONE,
            uses_name_lookup=True,
            bypasses_name_lookup=False,
            success_may_update_argument=True,
        )
    if value == 0:
        return JournalTagIndexClassification(
            state=JournalTagIndexState.ZERO,
            uses_name_lookup=True,
            bypasses_name_lookup=False,
            success_may_update_argument=False,
        )
    if value > 0:
        return JournalTagIndexClassification(
            state=JournalTagIndexState.POSITIVE,
            uses_name_lookup=False,
            bypasses_name_lookup=True,
            success_may_update_argument=False,
        )
    return JournalTagIndexClassification(
        state=JournalTagIndexState.BELOW_NEGATIVE_ONE,
        uses_name_lookup=True,
        bypasses_name_lookup=False,
        success_may_update_argument=True,
    )


def classify_event_condition_name(name: str | None) -> EventConditionNameFact:
    """Validate and measure one event condition name as facts."""
    if name is None:
        return EventConditionNameFact(
            name=None,
            identifier_valid=None,
            first_character_allowed=None,
            invalid_characters=(),
            byte_length=None,
            within_length_limit=None,
            exceeds_length_limit=False,
        )
    try:
        encoded = name.encode("cp1252")
    except UnicodeEncodeError:
        encoded = name.encode("utf-8")
    issues: list[EventNameIssue] = []
    if not name:
        issues.append(EventNameIssue.EMPTY)
    invalid = tuple(
        character for character in name if not (character.isalpha() or character.isdigit() or character in {"_", "$"})
    )
    if invalid:
        issues.append(EventNameIssue.INVALID_CHARACTER)
    first = name[0] if name else ""
    first_allowed = bool(name) and not first.isdigit() and first != "$" and (first.isalpha() or first == "_")
    if name and not first_allowed and not first.isdigit() and first != "$":
        issues.append(EventNameIssue.INVALID_FIRST_CHARACTER)
    if name and (first.isdigit() or first == "$"):
        issues.append(EventNameIssue.INVALID_FIRST_CHARACTER)
    too_long = len(encoded) > EVENT_CONDITION_NAME_LIMIT_BYTES
    if too_long:
        issues.append(EventNameIssue.TOO_LONG)
    identifier_valid = bool(name) and first_allowed and not invalid
    return EventConditionNameFact(
        name=name,
        identifier_valid=identifier_valid,
        first_character_allowed=first_allowed,
        invalid_characters=invalid,
        byte_length=len(encoded),
        within_length_limit=not too_long,
        exceeds_length_limit=too_long,
        issues=tuple(issues),
    )


def event_condition_name_fact(
    name: str | None,
    *,
    call: ResolvedCall | None = None,
    argument_position: int | None = None,
    parameter: str | None = None,
    written: str | None = None,
) -> EventConditionNameFact:
    """Return a condition-name fact carrying its call site when known."""
    base = classify_event_condition_name(name)
    if call is None:
        return replace(base, written=written)
    return EventConditionNameFact(
        name=base.name,
        identifier_valid=base.identifier_valid,
        first_character_allowed=base.first_character_allowed,
        invalid_characters=base.invalid_characters,
        byte_length=base.byte_length,
        within_length_limit=base.within_length_limit,
        exceeds_length_limit=base.exceeds_length_limit,
        length_limit_bytes=base.length_limit_bytes,
        comparison_case_sensitive=base.comparison_case_sensitive,
        issues=base.issues,
        call=call,
        argument_position=argument_position,
        parameter=parameter,
        written=written,
    )


def compare_journal_layouts(left: JournalRecordLayout, right: JournalRecordLayout) -> JournalLayoutCompatibility:
    """Compare ordered scalar components and resolved datatypes by position.

    Names are ignored, so a rename never matters. Count and datatype mismatches
    are incompatible. Reordering equal datatypes remains compatible.
    """
    if not left.complete or not right.complete:
        return JournalLayoutCompatibility(
            left=left,
            right=right,
            status=JournalLayoutStatus.UNRESOLVED,
            mismatch=JournalLayoutMismatch.UNRESOLVED,
        )
    if len(left.components) != len(right.components):
        return JournalLayoutCompatibility(
            left=left,
            right=right,
            status=JournalLayoutStatus.INCOMPATIBLE,
            mismatch=JournalLayoutMismatch.COUNT,
            mismatch_positions=(min(len(left.components), len(right.components)) + 1,),
        )
    mismatches: list[int] = []
    for left_component, right_component in zip(left.components, right.components, strict=True):
        if left_component.datatype != right_component.datatype:
            mismatches.append(left_component.position)
    if mismatches:
        return JournalLayoutCompatibility(
            left=left,
            right=right,
            status=JournalLayoutStatus.INCOMPATIBLE,
            mismatch=JournalLayoutMismatch.TYPE,
            mismatch_positions=tuple(mismatches),
        )
    return JournalLayoutCompatibility(
        left=left,
        right=right,
        status=JournalLayoutStatus.COMPATIBLE,
        mismatch=JournalLayoutMismatch.NONE,
    )


def _associate_journals(
    write: JournalIdentity,
    read: JournalIdentity,
    tag: JournalTag,
) -> JournalAssociation:
    if write.has_journal_name and read.has_journal_name:
        same = (write.journal_node, write.journal_name) == (read.journal_node, read.journal_name)
        status = JournalAssociationStatus.SAME if same else JournalAssociationStatus.DIFFERENT
    elif write.channel_storage is not None and read.channel_storage is not None:
        same = write.channel_storage == read.channel_storage
        status = JournalAssociationStatus.SAME if same else JournalAssociationStatus.DIFFERENT
    else:
        status = JournalAssociationStatus.UNRESOLVED
    return JournalAssociation(
        status=status,
        write_journal=write,
        read_journal=read,
        tag=tag,
    )


def _event_queue_components() -> tuple[EventQueueLayoutComponent, ...]:
    components: list[EventQueueLayoutComponent] = []
    fields = BUILTIN_RECORD_SPECS.get("EventQueueItem", ())
    position = 0
    for field_name, datatype in fields:
        if fold_identifier(field_name) == fold_identifier("Time"):
            for component in ("Date", "Time"):
                position += 1
                components.append(
                    EventQueueLayoutComponent(
                        position=position,
                        name=f"{field_name}.{component}",
                        datatype=ScalarDatatype.INTEGER.value,
                        record_field=field_name,
                        time_component=component,
                    )
                )
            continue
        position += 1
        components.append(
            EventQueueLayoutComponent(
                position=position,
                name=field_name,
                datatype=format_datatype(datatype),
                record_field=field_name,
            )
        )
    return tuple(components)


EVENT_QUEUE_OUTPUT_LAYOUT: Final[EventQueueOutputLayoutFact] = EventQueueOutputLayoutFact(
    call=None,
    function_name="GetFirstEventMgrQue",
    queue_argument_position=1,
    element_argument_position=2,
    overflow_argument_position=3,
    status_argument_position=4,
    record_name="EventQueueItem",
    components=_event_queue_components(),
    overflow_name="OverFlow",
    overflow_datatype=ScalarDatatype.BOOLEAN.value,
)


@dataclass(frozen=True, slots=True)
class _AssignmentLiteral:
    module_path: tuple[str, ...]
    name_key: str
    offset: int
    value: InitValue | None
    active_until: int | None = None


def _unwrap_literal(value: object) -> InitValue | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (IntLiteral, int)):
        return int(value)
    if isinstance(value, (FloatLiteral, float)):
        return float(value)
    if isinstance(value, str):
        return value
    if isinstance(value, UnaryOp):
        inner = _unwrap_literal(value.operand)
        if isinstance(inner, bool) or not isinstance(inner, (int, float)):
            return None
        if value.op == "-":
            return -inner
        return inner
    return None


def _module_path_for_parents(parents: Sequence[object], program_name: str) -> tuple[str, ...]:
    path: list[str] = []
    for parent in parents:
        if isinstance(parent, BasePicture):
            path.append(program_name)
        elif isinstance(parent, (SingleModule, FrameModule)):
            path.append(parent.header.name)
        elif isinstance(parent, ModuleTypeDef):
            path.append(f"TypeDef:{parent.name}")
        elif isinstance(parent, ModuleTypeInstance):
            path.append(parent.header.name)
    return tuple(path)


_SPAN_BEARING_NODES = (
    Assignment,
    BinOp,
    BoolOp,
    CodeComment,
    Compare,
    FloatLiteral,
    FuncCall,
    FuncCallStmt,
    IfStmt,
    IntLiteral,
    NotOp,
    TernaryOp,
    UnaryOp,
    VarRef,
)


def _span_of(node: object) -> SourceSpan | None:
    if not isinstance(node, _SPAN_BEARING_NODES):
        return None
    return node.span if isinstance(node.span, SourceSpan) else None


def _first_span_start(nodes: Sequence[object]) -> int | None:
    starts = [span.start for node in nodes if (span := _span_of(node)) is not None]
    return min(starts) if starts else None


def _if_end_offset(statement: IfStmt) -> int | None:
    own = _span_of(statement)
    if own is not None:
        return own.end
    ends: list[int] = []
    for condition, body in statement.branches:
        condition_span = _span_of(condition)
        if condition_span is not None:
            ends.append(condition_span.end)
        ends.extend(span.end for item in body if (span := _span_of(item)) is not None)
    for item in statement.else_block or ():
        span = _span_of(item)
        if span is not None:
            ends.append(span.end)
    return max(ends) if ends else None


type _AssignmentState = dict[str, InitValue | None]


def _same_assignment_value(left: InitValue | None, right: InitValue | None) -> bool:
    return type(left) is type(right) and left == right


class _AssignmentCollector:
    """Deterministic control-flow collector for assignment facts."""

    def __init__(self, program_name: str) -> None:
        self.program_name = program_name
        self.collected: list[_AssignmentLiteral] = []

    def collect(self, picture: BasePicture) -> tuple[_AssignmentLiteral, ...]:
        self.visit(picture, (), {}, None)
        return tuple(self.collected)

    def collect_code(self, modulecode: ModuleCode, module_path: tuple[str, ...]) -> tuple[_AssignmentLiteral, ...]:
        self.visit(modulecode, module_path, {}, None)
        return tuple(self.collected)

    def record(
        self,
        module_path: tuple[str, ...],
        name_key: str,
        offset: int,
        value: InitValue | None,
        active_until: int | None,
    ) -> None:
        self.collected.append(
            _AssignmentLiteral(
                module_path=module_path,
                name_key=name_key,
                offset=offset,
                value=value,
                active_until=active_until,
            )
        )

    def visit_sequence(
        self,
        items: Sequence[object],
        module_path: tuple[str, ...],
        state: _AssignmentState,
        active_until: int | None,
    ) -> None:
        for item in items:
            self.visit(item, module_path, state, active_until)

    @staticmethod
    def _branch_starts(statement: IfStmt, if_end: int) -> tuple[list[int | None], int | None]:
        branch_starts: list[int | None] = []
        for condition, body in statement.branches:
            condition_span = _span_of(condition)
            branch_starts.append(condition_span.start if condition_span is not None else _first_span_start(body))
        else_block = statement.else_block
        else_start = _first_span_start(else_block) if else_block else None
        next_known = else_start if else_start is not None else if_end
        for index in range(len(branch_starts) - 1, -1, -1):
            start = branch_starts[index]
            if start is None:
                branch_starts[index] = next_known
            else:
                next_known = start
        return branch_starts, else_start

    def _merge_paths(
        self,
        state: _AssignmentState,
        path_states: Sequence[_AssignmentState],
        module_path: tuple[str, ...],
        offset: int,
        active_until: int | None,
    ) -> _AssignmentState:
        keys = sorted({key for path_state in path_states for key in path_state})
        merged = dict(state)
        for key in keys:
            known: list[InitValue] = []
            complete = True
            for path_state in path_states:
                if key not in path_state:
                    complete = False
                    break
                value = path_state[key]
                if value is None:
                    complete = False
                    break
                known.append(value)
            merged_value: InitValue | None = (
                known[0] if complete and all(value == known[0] for value in known) else None
            )
            if key in state and _same_assignment_value(state[key], merged_value):
                continue
            merged[key] = merged_value
            self.record(module_path, key, offset, merged_value, active_until)
        return merged

    def visit_if(
        self,
        statement: IfStmt,
        module_path: tuple[str, ...],
        state: _AssignmentState,
        active_until: int | None,
    ) -> None:
        if_end = _if_end_offset(statement)
        if if_end is None:
            return
        branch_starts, else_start = self._branch_starts(statement, if_end)
        path_states: list[_AssignmentState] = []
        for index, (_condition, body) in enumerate(statement.branches):
            next_start = branch_starts[index + 1] if index + 1 < len(branch_starts) else else_start
            branch_end = next_start if next_start is not None else if_end
            branch_state = dict(state)
            self.visit_sequence(body, module_path, branch_state, branch_end)
            path_states.append(branch_state)
        else_block = statement.else_block
        if else_block is not None:
            else_state = dict(state)
            self.visit_sequence(else_block, module_path, else_state, if_end)
            path_states.append(else_state)
        else:
            path_states.append(dict(state))
        merged = self._merge_paths(state, path_states, module_path, if_end, active_until)
        state.clear()
        state.update(merged)

    def visit(
        self,
        node: object,
        module_path: tuple[str, ...],
        state: _AssignmentState,
        active_until: int | None,
    ) -> None:
        path = module_path
        resets_scope = False
        if isinstance(node, BasePicture):
            path = (self.program_name,)
            resets_scope = True
        elif isinstance(node, (SingleModule, FrameModule)):
            path = (*module_path, node.header.name)
            resets_scope = True
        elif isinstance(node, ModuleTypeDef):
            path = (*module_path, f"TypeDef:{node.name}")
            resets_scope = True
        elif isinstance(node, ModuleTypeInstance):
            path = (*module_path, node.header.name)
            resets_scope = True
        if resets_scope:
            state = {}
        if isinstance(node, IfStmt):
            self.visit_if(node, path, state, active_until)
            return
        if isinstance(node, Assignment):
            span = _span_of(node)
            if span is not None:
                name_key = fold_identifier(node.target.name)
                value = _unwrap_literal(node.value)
                state[name_key] = value
                self.record(path, name_key, span.start, value, active_until)
            return
        for _relation, child in iter_child_nodes(node):
            self.visit(child, path, state, active_until)


def _collect_code_assignments(
    modulecode: ModuleCode,
    module_path: tuple[str, ...],
) -> tuple[_AssignmentLiteral, ...]:
    return _AssignmentCollector("").collect_code(modulecode, module_path)


def _collect_assignments(picture: BasePicture, program_name: str) -> tuple[_AssignmentLiteral, ...]:
    """Collect ordered assignment facts with conservative control-flow state.

    The walker follows the AST's structural child order. An assignment whose
    value is not a literal is recorded with ``value=None`` so it invalidates
    any earlier literal instead of leaving it current. ``IfStmt`` branches are
    evaluated from the same incoming state; branch-local assignments expire at
    the branch boundary, and a merge event after the statement records a value
    only when every reachable path agrees on one known literal.
    """
    return _AssignmentCollector(program_name).collect(picture)


def _storage_contains(
    destination: StorageIdentity | None, key: StorageIdentity | None
) -> tuple[bool | None, tuple[str, ...] | None]:
    if destination is None or key is None:
        return None, None
    if destination.owner != key.owner or destination.module_path != key.module_path:
        return False, None
    destination_segments = destination.folded_segments
    key_segments = key.folded_segments
    if (
        len(key_segments) < len(destination_segments)
        or key_segments[: len(destination_segments)] != destination_segments
    ):
        return False, None
    suffix = key_segments[len(destination_segments) :]
    return True, suffix


def _layout_call_key(fact: JournalCallLayoutFact) -> tuple[str, str, int, str, tuple[str, ...]]:
    return (
        fact.call.owner,
        fact.call.source,
        fact.call.offset,
        fact.call.name,
        fact.call.instance_path,
    )


@dataclass(slots=True)
class _FactBuilder:
    definitions: Mapping[str, ResolvedDefinition]
    assignments: Mapping[str, tuple[_AssignmentLiteral, ...]]
    assignment_index: dict[tuple[str, tuple[str, ...], str], tuple[_AssignmentLiteral, ...]] = field(
        default_factory=dict[tuple[str, tuple[str, ...], str], tuple[_AssignmentLiteral, ...]]
    )
    assignment_offsets: dict[tuple[str, tuple[str, ...], str], tuple[int, ...]] = field(
        default_factory=dict[tuple[str, tuple[str, ...], str], tuple[int, ...]]
    )
    journal_layouts: list[JournalCallLayoutFact] = field(default_factory=list[JournalCallLayoutFact])
    journal_layout_comparisons: list[JournalLayoutComparisonFact] = field(
        default_factory=list[JournalLayoutComparisonFact]
    )
    journal_tags: list[JournalTagFact] = field(default_factory=list[JournalTagFact])
    journal_tag_indices: list[JournalTagIndexFact] = field(default_factory=list[JournalTagIndexFact])
    journal_filtered_reads: list[JournalFilteredReadFact] = field(default_factory=list[JournalFilteredReadFact])
    journal_channel_effects: list[JournalChannelEffectFact] = field(default_factory=list[JournalChannelEffectFact])
    journal_actions: list[JournalActionFact] = field(default_factory=list[JournalActionFact])
    journal_effects: list[JournalEffectFact] = field(default_factory=list[JournalEffectFact])
    event_names: list[EventConditionNameFact] = field(default_factory=list[EventConditionNameFact])
    event_registrations: list[EventRegistrationFact] = field(default_factory=list[EventRegistrationFact])
    event_definitions: list[EventDefinitionFact] = field(default_factory=list[EventDefinitionFact])
    event_constraints: list[EventValueConstraintFact] = field(default_factory=list[EventValueConstraintFact])
    event_triggers: list[EventTriggerFact] = field(default_factory=list[EventTriggerFact])
    event_object_calls: list[EventObjectCallFact] = field(default_factory=list[EventObjectCallFact])
    event_failures: list[EventFailureFact] = field(default_factory=list[EventFailureFact])
    event_time_filter_effects: list[EventTimeFilterStatusEffectFact] = field(
        default_factory=list[EventTimeFilterStatusEffectFact]
    )
    interactor_properties: list[InteractorEventPropertiesFact] = field(
        default_factory=list[InteractorEventPropertiesFact]
    )
    event_queue_outputs: list[EventQueueOutputLayoutFact] = field(default_factory=list[EventQueueOutputLayoutFact])
    relationships: list[SemanticCallRelationship] = field(default_factory=list[SemanticCallRelationship])
    definitions_list: tuple[ResolvedDefinition, ...] = ()
    indexed_definitions: tuple[ResolvedDefinition, ...] | None = None
    datatype_definitions_by_name: dict[str, list[ResolvedDefinition]] = field(
        default_factory=dict[str, list[ResolvedDefinition]]
    )
    field_definitions_by_key: dict[tuple[str, str], list[ResolvedDefinition]] = field(
        default_factory=dict[tuple[str, str], list[ResolvedDefinition]]
    )
    datatype_owners_by_name: dict[str, dict[str, str]] = field(default_factory=dict[str, dict[str, str]])
    tag_by_call: dict[tuple[str, str, int, str, tuple[str, ...]], JournalTag] = field(
        default_factory=dict[tuple[str, str, int, str, tuple[str, ...]], JournalTag]
    )
    instance_calls: list[ResolvedCall] = field(default_factory=list[ResolvedCall])
    channel_journal_names: dict[StorageIdentity, tuple[str | None, str | None]] = field(
        default_factory=dict[StorageIdentity, tuple[str | None, str | None]]
    )

    @classmethod
    def create(
        cls,
        units: Sequence[SemanticUnitContext],
        definitions: Sequence[ResolvedDefinition],
        expanded_code_blocks: Sequence[tuple[str, tuple[str, ...], ModuleCode]] = (),
    ) -> _FactBuilder:
        raw_assignments: dict[str, list[_AssignmentLiteral]] = {}
        for unit in units:
            raw_assignments.setdefault(unit.owner, []).extend(_collect_assignments(unit.program_code, unit.program))
        code_assignment_cache: dict[int, tuple[_AssignmentLiteral, ...]] = {}
        for owner, module_path, modulecode in expanded_code_blocks:
            cached_code = code_assignment_cache.get(id(modulecode))
            if cached_code is None:
                cached_code = _collect_code_assignments(modulecode, module_path)
                code_assignment_cache[id(modulecode)] = cached_code
                facts = cached_code
            else:
                facts = tuple(replace(item, module_path=module_path) for item in cached_code)
            raw_assignments.setdefault(owner, []).extend(facts)
        assignments: dict[str, tuple[_AssignmentLiteral, ...]] = {}
        assignment_index: dict[tuple[str, tuple[str, ...], str], tuple[_AssignmentLiteral, ...]] = {}
        assignment_offsets: dict[tuple[str, tuple[str, ...], str], tuple[int, ...]] = {}
        for owner, items in raw_assignments.items():
            assignments[owner] = tuple(items)
            buckets: dict[tuple[str, tuple[str, ...], str], list[_AssignmentLiteral]] = {}
            for item in items:
                buckets.setdefault((owner, item.module_path, item.name_key), []).append(item)
            for key, bucket in buckets.items():
                ordered = tuple(sorted(bucket, key=lambda item: item.offset))
                assignment_index[key] = ordered
                assignment_offsets[key] = tuple(item.offset for item in ordered)
        builder = cls(
            definitions={definition.key: definition for definition in definitions},
            assignments=assignments,
            assignment_index=assignment_index,
            assignment_offsets=assignment_offsets,
            definitions_list=tuple(definitions),
        )
        builder._ensure_definition_indexes()
        return builder

    def _ensure_definition_indexes(self) -> None:
        if self.indexed_definitions is self.definitions_list:
            return
        datatype_by_name: dict[str, list[ResolvedDefinition]] = {}
        field_by_key: dict[tuple[str, str], list[ResolvedDefinition]] = {}
        owners_by_name: dict[str, dict[str, str]] = {}
        for definition in self.definitions_list:
            if definition.kind is SymbolKind.DATATYPE:
                folded_name = fold_identifier(definition.name)
                datatype_by_name.setdefault(folded_name, []).append(definition)
                owner_map = owners_by_name.setdefault(folded_name, {})
                owner_map.setdefault(fold_identifier(definition.owner), definition.owner)
                continue
            if definition.kind is not SymbolKind.FIELD or not definition.module_path:
                continue
            record_segment = definition.module_path[-1]
            record_key = fold_identifier(record_segment.removeprefix("TypeDef:"))
            field_by_key.setdefault((record_key, fold_identifier(definition.name)), []).append(definition)
        self.datatype_definitions_by_name = datatype_by_name
        self.field_definitions_by_key = field_by_key
        self.datatype_owners_by_name = owners_by_name
        self.indexed_definitions = self.definitions_list

    def _ensure_assignment_index(self) -> None:
        if self.assignment_index or not self.assignments:
            return
        index: dict[tuple[str, tuple[str, ...], str], tuple[_AssignmentLiteral, ...]] = {}
        offsets: dict[tuple[str, tuple[str, ...], str], tuple[int, ...]] = {}
        for owner, items in self.assignments.items():
            buckets: dict[tuple[str, tuple[str, ...], str], list[_AssignmentLiteral]] = {}
            for item in items:
                buckets.setdefault((owner, item.module_path, item.name_key), []).append(item)
            for key, bucket in buckets.items():
                ordered = tuple(sorted(bucket, key=lambda item: item.offset))
                index[key] = ordered
                offsets[key] = tuple(item.offset for item in ordered)
        self.assignment_index = index
        self.assignment_offsets = offsets

    def argument_fact(self, site: SemanticCallSite, position: int) -> CallArgumentFact | None:
        call = site.call
        if 1 <= position <= len(call.argument_facts):
            return call.argument_facts[position - 1]
        return None

    def raw_argument(self, site: SemanticCallSite, position: int) -> object | None:
        if 1 <= position <= len(site.arguments):
            return site.arguments[position - 1]
        return None

    @overload
    def parameter_position(self, call: ResolvedCall, name: str, fallback: int) -> int: ...

    @overload
    def parameter_position(self, call: ResolvedCall, name: str, fallback: None = None) -> int | None: ...

    def parameter_position(self, call: ResolvedCall, name: str, fallback: int | None = None) -> int | None:
        signature = call.signature
        if signature is not None:
            folded = fold_identifier(name)
            for index, parameter in enumerate(signature.parameters, start=1):
                if fold_identifier(parameter.name) == folded:
                    return index
        return fallback

    def parameter_direction(self, call: ResolvedCall, position: int) -> str | None:
        signature = call.signature
        if signature is not None and 1 <= position <= len(signature.parameters):
            return signature.parameters[position - 1].direction
        return None

    def parameter_name(self, call: ResolvedCall, position: int) -> str | None:
        signature = call.signature
        if signature is not None and 1 <= position <= len(signature.parameters):
            return signature.parameters[position - 1].name
        return None

    def written_argument(self, site: SemanticCallSite, position: int) -> str | None:
        raw = self.raw_argument(site, position)
        if isinstance(raw, str):
            return raw
        if isinstance(raw, VarRef):
            return raw.name
        if isinstance(raw, (IntLiteral, int, FloatLiteral, float, bool)):
            return str(raw)
        return None

    def resolve_argument_value(self, site: SemanticCallSite, position: int) -> InitValue | None:
        raw = self.raw_argument(site, position)
        direct = _unwrap_literal(raw)
        if direct is not None:
            return direct
        if not isinstance(raw, VarRef):
            return None
        assignment = self._latest_assignment_record(site, raw.name)
        if assignment is not None:
            return assignment.value
        storage = self.argument_storage(site, position)
        if storage is not None and storage.literal_value is not None:
            return storage.literal_value
        fact = self.argument_fact(site, position)
        if fact is None or fact.reference_key is None:
            return None
        definition = self.definitions.get(fact.reference_key)
        if definition is None or definition.initializer is None:
            return None
        return _unwrap_literal(definition.initializer)

    def _latest_assignment_record(self, site: SemanticCallSite, name: str) -> _AssignmentLiteral | None:
        call = site.call
        if call.offset < 0:
            return None
        self._ensure_assignment_index()
        key = (call.owner, call.module_path, fold_identifier(name))
        items = self.assignment_index.get(key)
        offsets = self.assignment_offsets.get(key)
        if not items or offsets is None:
            return None
        limit = bisect_left(offsets, call.offset)
        for index in range(limit - 1, -1, -1):
            item = items[index]
            if item.active_until is None or call.offset < item.active_until:
                return item
        return None

    def latest_assignment(self, site: SemanticCallSite, name: str) -> InitValue | None:
        assignment = self._latest_assignment_record(site, name)
        return None if assignment is None else assignment.value

    def argument_storage(self, site: SemanticCallSite, position: int) -> ResolvedVariableStorage | None:
        raw = self.raw_argument(site, position)
        if not isinstance(raw, VarRef) or site.scope is None:
            return None
        return resolve_variable_storage(raw, site.scope, None, site.type_graph)

    def argument_reference_key(self, site: SemanticCallSite, position: int) -> str | None:
        fact = self.argument_fact(site, position)
        return fact.reference_key if fact is not None else None

    def argument_datatype(self, site: SemanticCallSite, position: int) -> str | None:
        storage = self.argument_storage(site, position)
        if storage is not None and storage.datatype is not None:
            return format_datatype(storage.datatype)
        fact = self.argument_fact(site, position)
        return fact.datatype if fact is not None else None

    def add_relationship(
        self,
        *,
        call: ResolvedCall,
        domain: str,
        kind: SemanticRelationshipKind,
        operation: str,
        subject: str | None = None,
        argument_position: int | None = None,
        target_key: str | None = None,
        storage: StorageIdentity | None = None,
        field_offset: FieldPath | None = None,
        related_keys: tuple[str, ...] = (),
        detail: str | None = None,
    ) -> None:
        self.relationships.append(
            SemanticCallRelationship(
                call=call,
                domain=domain,
                kind=kind,
                operation=operation,
                subject=subject,
                argument_position=argument_position,
                target_key=target_key,
                storage=storage,
                field_offset=field_offset if field_offset is not None else FieldPath(),
                related_keys=related_keys,
                detail=detail,
            )
        )

    def record_definition_key_for(self, record_name: str, owner: str) -> str | None:
        self._ensure_definition_indexes()
        matches = self.datatype_definitions_by_name.get(fold_identifier(record_name), ())
        if not matches:
            return None
        for definition in matches:
            if definition.owner == owner:
                return definition.key
        if len(matches) == 1:
            return matches[0].key
        return None

    def field_definition_key_for(self, record_name: str, field_name: str, owner: str) -> str | None:
        self._ensure_definition_indexes()
        matches = self.field_definitions_by_key.get(
            (fold_identifier(record_name), fold_identifier(field_name)),
            (),
        )
        if not matches:
            return None
        for definition in matches:
            if definition.owner == owner:
                return definition.key
        if len(matches) == 1:
            return matches[0].key
        return None

    def layout_from_datatype(
        self,
        graph: TypeGraph,
        datatype: str,
        *,
        call: ResolvedCall,
        position: int,
        parameter: str,
        role: JournalLayoutRole,
        journal: JournalIdentity | None = None,
    ) -> None:
        layout = self.make_layout(graph, datatype, call.owner)
        if layout is None:
            return
        fact = JournalCallLayoutFact(
            call=call,
            argument_position=position,
            parameter=parameter,
            role=role,
            layout=layout,
            journal=journal if journal is not None else JournalIdentity(),
        )
        self.journal_layouts.append(fact)

    def _record_owner_unit_key(self, record: RecordDef, fallback: str) -> str:
        owner = record.owner
        if owner[0] != "unit" or owner[1] is None:
            return fallback
        self._ensure_definition_indexes()
        owners = self.datatype_owners_by_name.get(fold_identifier(record.name))
        if owners is None:
            return fallback
        return owners.get(fold_identifier(owner[1]), fallback)

    def make_layout(self, graph: TypeGraph, datatype: str, owner: str) -> JournalRecordLayout | None:
        record = graph.record_in_context(datatype)
        if record is not None:
            record_owner = self._record_owner_unit_key(record, owner)
            record_key = self.record_definition_key_for(record.name, record_owner)
            if not record.shape_known:
                return JournalRecordLayout(
                    record_name=record.name,
                    definition_key=record_key,
                    components=(),
                    complete=False,
                )
            components: list[JournalLayoutComponent] = []
            complete = self._append_record_components(
                graph,
                record,
                owner,
                (),
                (),
                frozenset(),
                components,
            )
            return JournalRecordLayout(
                record_name=record.name,
                definition_key=record_key,
                components=tuple(components),
                complete=complete,
            )
        normalized = normalize_builtin_datatype(datatype)
        if isinstance(normalized, ScalarDatatype):
            return JournalRecordLayout(
                record_name=None,
                definition_key=None,
                components=(JournalLayoutComponent(position=1, name=None, datatype=normalized.value),),
                complete=True,
            )
        return None

    def _append_record_components(
        self,
        graph: TypeGraph,
        record: RecordDef,
        owner: str,
        prefix: tuple[str, ...],
        folded_prefix: tuple[str, ...],
        ancestors: frozenset[str],
        components: list[JournalLayoutComponent],
    ) -> bool:
        record_key = fold_identifier(record.name)
        if record_key in ancestors:
            return True
        next_ancestors = ancestors | {record_key}
        complete = True
        record_owner = self._record_owner_unit_key(record, owner)
        for field_def in record.fields_by_key.values():
            name_path = (*prefix, field_def.name)
            folded_path = (*folded_prefix, fold_identifier(field_def.name))
            if isinstance(field_def.datatype, ScalarDatatype):
                components.append(
                    JournalLayoutComponent(
                        position=len(components) + 1,
                        name=".".join(name_path),
                        datatype=field_def.datatype.value,
                        definition_key=self.field_definition_key_for(record.name, field_def.name, record_owner),
                        field_offset=folded_path,
                    )
                )
                continue
            nested = graph.record_in_context(str(field_def.datatype), record.owner)
            if nested is None or not nested.shape_known:
                components.append(
                    JournalLayoutComponent(
                        position=len(components) + 1,
                        name=".".join(name_path),
                        datatype=str(field_def.datatype),
                        definition_key=self.field_definition_key_for(record.name, field_def.name, record_owner),
                        field_offset=folded_path,
                    )
                )
                complete = False
                continue
            nested_complete = self._append_record_components(
                graph,
                nested,
                owner,
                name_path,
                folded_path,
                next_ancestors,
                components,
            )
            complete = complete and nested_complete
        return complete

    def build_journal(self, site: SemanticCallSite) -> None:
        call = site.call
        target = fold_identifier(call.target or call.name).lower()
        if target not in _JOURNAL_TARGETS:
            return
        tag_position = self.parameter_position(call, "Tag")
        status_position = self.parameter_position(call, "Status")
        if target in {
            "openjournalchannel",
            "closejournalchannel",
            "writejournalentry",
            "readnextjournalentry",
            "readjournalentryfilt",
        }:
            self._build_journal_channel_facts(site, target, status_position)
        if tag_position is not None:
            self._build_journal_tag_fact(site, tag_position, target)
        if target == "writejournalentry":
            tag_index_position = self.parameter_position(call, "TagIndex", 5)
            self._build_tag_index_fact(site, tag_index_position)
        if target == "readjournalentryfilt":
            self._build_filtered_read_fact(site)
        journal_identity = self._resolve_journal_identity(site)
        if target in {"writejournalentry", "writejousingleentry"}:
            variable_position = self.parameter_position(call, "Variable", 4 if target == "writejournalentry" else 5)
            datatype = self.argument_datatype(site, variable_position)
            if datatype is not None:
                self.layout_from_datatype(
                    site.type_graph,
                    datatype,
                    call=call,
                    position=variable_position,
                    parameter="Variable",
                    role=JournalLayoutRole.WRITE_ENTRY,
                    journal=journal_identity,
                )
        if target in {"readnextjournalentry", "readjournalentryfilt"}:
            variable_position = self.parameter_position(call, "Variable", 4)
            datatype = self.argument_datatype(site, variable_position)
            if datatype is not None:
                role = (
                    JournalLayoutRole.FILTERED_DESTINATION
                    if target == "readjournalentryfilt"
                    else JournalLayoutRole.READ_DESTINATION
                )
                self.layout_from_datatype(
                    site.type_graph,
                    datatype,
                    call=call,
                    position=variable_position,
                    parameter="Variable",
                    role=role,
                    journal=journal_identity,
                )
        if target in {"writejournalentry", "writejousingleentry", "readnextjournalentry", "readjournalentryfilt"}:
            self._build_journal_data_effects(site, target, status_position)

    def _resolve_journal_identity(self, site: SemanticCallSite) -> JournalIdentity:
        call = site.call
        channel_position = self.parameter_position(call, "JournalChannel")
        channel_storage: StorageIdentity | None = None
        channel_reference_key: str | None = None
        if channel_position is not None:
            storage = self.argument_storage(site, channel_position)
            channel_storage = None if storage is None else storage.identity
            channel_reference_key = self.argument_reference_key(site, channel_position)
        journal_node: str | None = None
        node_position = self.parameter_position(call, "JournalNode")
        if node_position is not None:
            node_value = self.resolve_argument_value(site, node_position)
            if isinstance(node_value, str):
                journal_node = node_value
        journal_name: str | None = None
        name_position = self.parameter_position(call, "Jname")
        if name_position is not None:
            name_value = self.resolve_argument_value(site, name_position)
            if isinstance(name_value, str):
                journal_name = name_value
        identity = JournalIdentity(
            channel_storage=channel_storage,
            channel_reference_key=channel_reference_key,
            journal_node=journal_node,
            journal_name=journal_name,
        )
        if channel_storage is not None and (journal_node is not None or journal_name is not None):
            previous = self.channel_journal_names.get(channel_storage, (None, None))
            self.channel_journal_names[channel_storage] = (
                journal_node if journal_node is not None else previous[0],
                journal_name if journal_name is not None else previous[1],
            )
        return identity

    def _canonical_journal_identity(self, identity: JournalIdentity) -> JournalIdentity:
        if identity.channel_storage is None:
            return identity
        mapped = self.channel_journal_names.get(identity.channel_storage)
        if mapped is None:
            return identity
        node = identity.journal_node if identity.journal_node is not None else mapped[0]
        name = identity.journal_name if identity.journal_name is not None else mapped[1]
        if node == identity.journal_node and name == identity.journal_name:
            return identity
        return replace(identity, journal_node=node, journal_name=name)

    def _build_journal_channel_facts(
        self,
        site: SemanticCallSite,
        target: str,
        status_position: int | None,
    ) -> None:
        call = site.call
        channel_position = self.parameter_position(call, "JournalChannel", 1)
        operation_map = {
            "openjournalchannel": JournalChannelOperation.OPEN,
            "closejournalchannel": JournalChannelOperation.CLOSE,
            "writejournalentry": JournalChannelOperation.WRITE,
            "readnextjournalentry": JournalChannelOperation.READ,
            "readjournalentryfilt": JournalChannelOperation.READ,
        }
        operation = operation_map[target]
        channel_storage = self.argument_storage(site, channel_position)
        channel_direction = self.parameter_direction(call, channel_position)
        channel_status_field = self._record_field_position("JChannelType", "Status")
        channel_status_offset = FieldPath((fold_identifier("Status"),))
        channel_status_storage = (
            channel_storage.identity.append_fields((fold_identifier("Status"),))
            if channel_storage is not None and channel_storage.identity is not None
            else None
        )
        explicit_storage = self.argument_storage(site, status_position) if status_position is not None else None
        explicit_key = self.argument_reference_key(site, status_position) if status_position is not None else None
        channel_key = self.argument_reference_key(site, channel_position)
        fact = JournalChannelEffectFact(
            call=call,
            operation=operation,
            channel_argument_position=channel_position,
            channel_parameter=self.parameter_name(call, channel_position) or "JournalChannel",
            channel_declared_direction=channel_direction,
            channel_reference_key=channel_key,
            channel_storage=None if channel_storage is None else channel_storage.identity,
            channel_status_written=True,
            channel_status_field_offset=channel_status_offset,
            channel_status_field_index=channel_status_field,
            channel_status_storage=channel_status_storage,
            channel_status_via_input_declared_argument=channel_direction in {"in", "in var"},
            explicit_status_argument_position=status_position,
            explicit_status_reference_key=explicit_key,
            explicit_status_storage=None if explicit_storage is None else explicit_storage.identity,
            explicit_status_written=status_position is not None,
            explicit_status_written_on_failure=status_position is not None,
        )
        self.journal_channel_effects.append(fact)
        self.journal_effects.append(
            JournalEffectFact(
                call=call,
                kind=JournalEffectKind.CHANNEL_STATUS_WRITE,
                parameter=fact.channel_parameter,
                argument_position=channel_position,
                target_key=channel_key,
                storage=channel_status_storage,
                field_offset=channel_status_offset,
                on_failure=True,
                record_field="Status",
                detail="channel status is separate from the explicit status argument",
            )
        )
        self.add_relationship(
            call=call,
            domain="journal",
            kind=SemanticRelationshipKind.WRITE,
            operation=f"channel-{operation.value}",
            subject="channel-status",
            argument_position=channel_position,
            target_key=channel_key,
            storage=channel_status_storage,
            field_offset=channel_status_offset,
            detail="channel status write through the channel argument",
        )
        if status_position is not None:
            self.journal_effects.append(
                JournalEffectFact(
                    call=call,
                    kind=JournalEffectKind.STATUS_WRITE,
                    parameter=self.parameter_name(call, status_position) or "Status",
                    argument_position=status_position,
                    target_key=explicit_key,
                    storage=None if explicit_storage is None else explicit_storage.identity,
                    field_offset=FieldPath() if explicit_storage is None else explicit_storage.field_offset,
                    on_failure=True,
                )
            )
            self.add_relationship(
                call=call,
                domain="journal",
                kind=SemanticRelationshipKind.WRITE,
                operation=f"channel-{operation.value}",
                subject="status",
                argument_position=status_position,
                target_key=explicit_key,
                storage=None if explicit_storage is None else explicit_storage.identity,
                field_offset=FieldPath() if explicit_storage is None else explicit_storage.field_offset,
                detail="explicit status write on failure",
            )

    def _build_journal_tag_fact(self, site: SemanticCallSite, position: int, target: str) -> JournalTagFact:
        call = site.call
        written = self.written_argument(site, position)
        value = self.resolve_argument_value(site, position)
        tag = journal_tag_identity(value) if isinstance(value, str) else None
        fact = JournalTagFact(
            call=call,
            argument_position=position,
            parameter=self.parameter_name(call, position) or "Tag",
            written=written,
            tag=tag,
        )
        self.journal_tags.append(fact)
        if tag is not None:
            self.tag_by_call[(call.owner, call.source, call.offset, call.name, call.instance_path)] = tag
            if tag.beyond_limit:
                self.add_relationship(
                    call=call,
                    domain="journal",
                    kind=SemanticRelationshipKind.CONSTRAINT,
                    operation="journal-tag",
                    subject="tag-identity",
                    argument_position=position,
                    detail=f"journal tag exceeds {JOURNAL_TAG_KEY_BYTES} bytes",
                )
        self._build_journal_action_fact(site, target, position, tag)
        return fact

    def _build_journal_action_fact(
        self,
        site: SemanticCallSite,
        target: str,
        tag_position: int,
        tag: JournalTag | None,
    ) -> None:
        if target not in {
            "writejournalentry",
            "writejousingleentry",
            "readnextjournalentry",
            "readjournalentryfilt",
        }:
            return
        call = site.call
        destination_position = self.parameter_position(call, "Variable", 4 if target != "writejousingleentry" else 5)
        destination_datatype = self.argument_datatype(site, destination_position)
        destination_is_string = (
            is_string_simple_type(destination_datatype) if destination_datatype is not None else None
        )
        is_write = target in {"writejournalentry", "writejousingleentry"}
        dictionary = tag is not None and tag.text == JOURNAL_DICTIONARY_TAG
        if dictionary and is_write:
            action = JournalAction.DICTIONARY_WRITE
            supported: bool | None = False
            reason: JournalDictionaryTagReason | None = JournalDictionaryTagReason.ORDINARY_WRITE_REJECTS_DICTIONARY_TAG
        elif dictionary:
            action = JournalAction.DICTIONARY_READ
            if destination_is_string is None:
                supported = None
                reason = JournalDictionaryTagReason.UNKNOWN_DESTINATION
            elif destination_is_string:
                supported = True
                reason = JournalDictionaryTagReason.SUPPORTED_STRING_DESTINATION
            else:
                supported = False
                reason = JournalDictionaryTagReason.NON_STRING_DESTINATION
        elif target == "readjournalentryfilt":
            action = JournalAction.FILTERED_READ
            supported = None
            reason = None
        else:
            action = JournalAction.WRITE if is_write else JournalAction.READ
            supported = None
            reason = None
        fact = JournalActionFact(
            call=call,
            action=action,
            tag=tag,
            tag_argument_position=tag_position,
            destination_argument_position=destination_position,
            destination_datatype=destination_datatype,
            destination_is_string=destination_is_string,
            supported=supported,
            rejection_reason=reason,
            dictionary_tag=dictionary,
        )
        self.journal_actions.append(fact)
        if dictionary:
            self.add_relationship(
                call=call,
                domain="journal",
                kind=SemanticRelationshipKind.CONSTRAINT,
                operation=action.value,
                subject="dictionary-tag",
                argument_position=tag_position,
                detail=f"dictionary tag action supported={supported}",
            )

    def _build_tag_index_fact(self, site: SemanticCallSite, position: int) -> None:
        call = site.call
        value_raw = self.resolve_argument_value(site, position)
        value = value_raw if isinstance(value_raw, int) and not isinstance(value_raw, bool) else None
        classification = classify_journal_tag_index(value)
        storage = self.argument_storage(site, position)
        argument_key = self.argument_reference_key(site, position)
        fact = JournalTagIndexFact(
            call=call,
            argument_position=position,
            parameter=self.parameter_name(call, position) or "TagIndex",
            written=self.written_argument(site, position),
            value=value,
            state=classification.state,
            uses_name_lookup=classification.uses_name_lookup,
            bypasses_name_lookup=classification.bypasses_name_lookup,
            success_may_update_argument=classification.success_may_update_argument,
            argument_key=argument_key,
            storage=None if storage is None else storage.identity,
            index_exposed=True,
        )
        self.journal_tag_indices.append(fact)
        if fact.success_may_update_argument:
            self.journal_effects.append(
                JournalEffectFact(
                    call=call,
                    kind=JournalEffectKind.UPDATE,
                    parameter=fact.parameter,
                    argument_position=position,
                    target_key=argument_key,
                    storage=fact.storage,
                    field_offset=FieldPath() if storage is None else storage.field_offset,
                    on_success_only=True,
                    detail="a successful write may update a negative tag index argument",
                )
            )
            self.add_relationship(
                call=call,
                domain="journal",
                kind=SemanticRelationshipKind.WRITE,
                operation="tag-index",
                subject=fact.state.value,
                argument_position=position,
                target_key=argument_key,
                storage=fact.storage,
                field_offset=FieldPath() if storage is None else storage.field_offset,
                detail="successful write may update negative tag index",
            )
        self.add_relationship(
            call=call,
            domain="journal",
            kind=SemanticRelationshipKind.CONSTRAINT,
            operation="tag-index",
            subject=fact.state.value,
            argument_position=position,
            target_key=argument_key,
            storage=fact.storage,
            field_offset=FieldPath() if storage is None else storage.field_offset,
            detail="positive tag index bypasses ordinary name lookup"
            if fact.bypasses_name_lookup
            else "tag index uses ordinary name lookup",
        )

    def _build_filtered_read_fact(self, site: SemanticCallSite) -> None:
        call = site.call
        destination_position = self.parameter_position(call, "Variable", 4)
        key_position = self.parameter_position(call, "VariableKey", 5)
        enable_position = self.parameter_position(call, "EnableKey", 6)
        status_position = self.parameter_position(call, "Status", 8)
        channel_position = self.parameter_position(call, "JournalChannel", 1)
        destination_storage = self.argument_storage(site, destination_position)
        key_storage = self.argument_storage(site, key_position)
        contained, suffix = _storage_contains(
            None if destination_storage is None else destination_storage.identity,
            None if key_storage is None else key_storage.identity,
        )
        fact = JournalFilteredReadFact(
            call=call,
            channel_argument_position=channel_position,
            destination_argument_position=destination_position,
            key_argument_position=key_position,
            enable_key_argument_position=enable_position,
            status_argument_position=status_position,
            destination_reference_key=self.argument_reference_key(site, destination_position),
            key_reference_key=self.argument_reference_key(site, key_position),
            destination_storage=None if destination_storage is None else destination_storage.identity,
            key_storage=None if key_storage is None else key_storage.identity,
            destination_field_offset=FieldPath() if destination_storage is None else destination_storage.field_offset,
            key_field_offset=FieldPath() if key_storage is None else key_storage.field_offset,
            key_contained_in_destination=contained,
            key_offset_within_destination=suffix,
            destination_key_read_before_replace=True,
            destination_replaced=True,
            status_written_on_failure=True,
        )
        self.journal_filtered_reads.append(fact)
        if contained is not None:
            self.add_relationship(
                call=call,
                domain="journal",
                kind=SemanticRelationshipKind.CONTAINMENT,
                operation="filtered-read",
                subject="key-in-destination",
                argument_position=key_position,
                target_key=fact.key_reference_key,
                storage=fact.key_storage,
                field_offset=fact.key_field_offset,
                related_keys=tuple(key for key in (fact.destination_reference_key,) if key is not None),
                detail=f"key contained in destination storage: {contained}",
            )
            self.journal_effects.append(
                JournalEffectFact(
                    call=call,
                    kind=JournalEffectKind.READ,
                    parameter=self.parameter_name(call, key_position) or "VariableKey",
                    argument_position=key_position,
                    target_key=fact.key_reference_key,
                    storage=fact.key_storage,
                    field_offset=fact.key_field_offset,
                    before_argument_position=destination_position,
                    detail="destination key values are read before the destination is replaced",
                )
            )
            enable_storage = self.argument_storage(site, enable_position)
            self.journal_effects.append(
                JournalEffectFact(
                    call=call,
                    kind=JournalEffectKind.READ,
                    parameter=self.parameter_name(call, enable_position) or "EnableKey",
                    argument_position=enable_position,
                    target_key=self.argument_reference_key(site, enable_position),
                    storage=None if enable_storage is None else enable_storage.identity,
                    field_offset=FieldPath() if enable_storage is None else enable_storage.field_offset,
                    before_argument_position=destination_position,
                )
            )
            self.journal_effects.append(
                JournalEffectFact(
                    call=call,
                    kind=JournalEffectKind.WRITE,
                    parameter=self.parameter_name(call, destination_position) or "Variable",
                    argument_position=destination_position,
                    target_key=fact.destination_reference_key,
                    storage=fact.destination_storage,
                    field_offset=fact.destination_field_offset,
                    detail="destination is replaced after its key values are read",
                )
            )
            self._build_journal_status_effect(site, status_position)

    def _build_journal_data_effects(
        self,
        site: SemanticCallSite,
        target: str,
        status_position: int | None,
    ) -> None:
        call = site.call
        if target in {"writejournalentry", "writejousingleentry"}:
            variable_position = self.parameter_position(call, "Variable", 4 if target == "writejournalentry" else 5)
            storage = self.argument_storage(site, variable_position)
            key = self.argument_reference_key(site, variable_position)
            self.journal_effects.append(
                JournalEffectFact(
                    call=call,
                    kind=JournalEffectKind.WRITE,
                    parameter=self.parameter_name(call, variable_position) or "Variable",
                    argument_position=variable_position,
                    target_key=key,
                    storage=None if storage is None else storage.identity,
                    field_offset=FieldPath() if storage is None else storage.field_offset,
                )
            )
            self.add_relationship(
                call=call,
                domain="journal",
                kind=SemanticRelationshipKind.WRITE,
                operation="write-entry",
                subject="entry-data",
                argument_position=variable_position,
                target_key=key,
                storage=None if storage is None else storage.identity,
                field_offset=FieldPath() if storage is None else storage.field_offset,
            )
        elif target == "readnextjournalentry":
            destination_position = self.parameter_position(call, "Variable", 4)
            storage = self.argument_storage(site, destination_position)
            key = self.argument_reference_key(site, destination_position)
            self.journal_effects.append(
                JournalEffectFact(
                    call=call,
                    kind=JournalEffectKind.WRITE,
                    parameter=self.parameter_name(call, destination_position) or "Variable",
                    argument_position=destination_position,
                    target_key=key,
                    storage=None if storage is None else storage.identity,
                    field_offset=FieldPath() if storage is None else storage.field_offset,
                )
            )
            self.add_relationship(
                call=call,
                domain="journal",
                kind=SemanticRelationshipKind.WRITE,
                operation="read-entry",
                subject="destination",
                argument_position=destination_position,
                target_key=key,
                storage=None if storage is None else storage.identity,
                field_offset=FieldPath() if storage is None else storage.field_offset,
            )
        self._build_journal_status_effect(site, status_position)

    def _build_journal_status_effect(self, site: SemanticCallSite, status_position: int | None) -> None:
        if status_position is None:
            return
        call = site.call
        storage = self.argument_storage(site, status_position)
        key = self.argument_reference_key(site, status_position)
        if any(
            effect.call is call and effect.kind is JournalEffectKind.STATUS_WRITE for effect in self.journal_effects
        ):
            return
        self.journal_effects.append(
            JournalEffectFact(
                call=call,
                kind=JournalEffectKind.STATUS_WRITE,
                parameter=self.parameter_name(call, status_position) or "Status",
                argument_position=status_position,
                target_key=key,
                storage=None if storage is None else storage.identity,
                field_offset=FieldPath() if storage is None else storage.field_offset,
                on_failure=True,
            )
        )
        self.add_relationship(
            call=call,
            domain="journal",
            kind=SemanticRelationshipKind.WRITE,
            operation="status",
            subject="status",
            argument_position=status_position,
            target_key=key,
            storage=None if storage is None else storage.identity,
            field_offset=FieldPath() if storage is None else storage.field_offset,
            detail="status is written on failure",
        )

    @staticmethod
    def _record_field_position(record_name: str, field_name: str) -> int | None:
        fields = BUILTIN_RECORD_SPECS.get(record_name)
        if fields is None:
            return None
        folded = fold_identifier(field_name)
        for index, (name, _datatype) in enumerate(fields):
            if fold_identifier(name) == folded:
                return index + 1
        return None

    def build_event(self, site: SemanticCallSite) -> None:
        call = site.call
        target = fold_identifier(call.target or call.name).lower()
        if target not in _EVENT_TARGETS:
            return
        self._build_event_name_fact(site)
        if target == "defineeventcondition":
            self._build_event_definition(site)
            self._build_event_definition_constraints(site)
        elif target == "triggerevent":
            self._build_trigger_fact(site)
            self._build_event_clamp_facts(site, include_time_filter=False)
        if target in {"eventconditionchange", "reseteventdelay"}:
            self._build_event_object_call(site, target)
        if target == "getfirsteventmgrque":
            self.event_queue_outputs.append(
                EventQueueOutputLayoutFact(
                    call=call,
                    function_name="GetFirstEventMgrQue",
                    queue_argument_position=1,
                    element_argument_position=2,
                    overflow_argument_position=3,
                    status_argument_position=4,
                    record_name=EVENT_QUEUE_OUTPUT_LAYOUT.record_name,
                    components=EVENT_QUEUE_OUTPUT_LAYOUT.components,
                    overflow_name=EVENT_QUEUE_OUTPUT_LAYOUT.overflow_name,
                    overflow_datatype=EVENT_QUEUE_OUTPUT_LAYOUT.overflow_datatype,
                )
            )
            self.add_relationship(
                call=call,
                domain="event",
                kind=SemanticRelationshipKind.WRITE,
                operation="event-queue-output",
                subject="queue-element",
                argument_position=2,
                detail="positional EventQueueItem layout with overflow output",
            )

    def _build_event_name_fact(self, site: SemanticCallSite) -> None:
        call = site.call
        signature = call.signature
        if signature is None:
            return
        for position, parameter in enumerate(signature.parameters, start=1):
            if fold_identifier(parameter.name) not in {
                fold_identifier("EventConditionName"),
                fold_identifier("EventCondName"),
            }:
                continue
            if parameter.direction == "out":
                continue
            value = self.resolve_argument_value(site, position)
            name = value if isinstance(value, str) else None
            fact = event_condition_name_fact(
                name,
                call=call,
                argument_position=position,
                parameter=parameter.name,
                written=self.written_argument(site, position),
            )
            self.event_names.append(fact)
            if fact.identifier_valid is False:
                self.event_failures.append(
                    EventFailureFact(
                        call=call,
                        kind=EventFailureKind.INVALID_CONDITION_NAME,
                        parameter=parameter.name,
                        argument_position=position,
                        value=name,
                    )
                )
            if fact.exceeds_length_limit:
                self.event_failures.append(
                    EventFailureFact(
                        call=call,
                        kind=EventFailureKind.CONDITION_NAME_TOO_LONG,
                        parameter=parameter.name,
                        argument_position=position,
                        value=name,
                    )
                )
            self.add_relationship(
                call=call,
                domain="event",
                kind=SemanticRelationshipKind.CONSTRAINT,
                operation="event-condition-name",
                subject="name",
                argument_position=position,
                detail=f"case-sensitive event name, byte length={fact.byte_length}",
            )
            break

    def _build_event_definition(self, site: SemanticCallSite) -> None:
        call = site.call
        name_fact = next((fact for fact in self.event_names if fact.call is call), None)
        if name_fact is None:
            name_fact = event_condition_name_fact(
                None,
                call=call,
                argument_position=self.parameter_position(call, "EventConditionName", 2),
                parameter="EventConditionName",
            )
        role_parameters = (
            (EventVariableRole.MONITORED, "MonitoredVar", 11),
            (EventVariableRole.OLD_MONITORED, "OldMonitoredVar", 12),
            (EventVariableRole.STATE, "EventState", 3),
            (EventVariableRole.TRANSITION_TIME, "TransitionTime", 10),
            (EventVariableRole.TEXT, "EventText", 6),
            (EventVariableRole.OBJECT, "EventObject", 1),
        )
        variables: list[EventVariableRegistration] = []
        for role, parameter_name, fallback in role_parameters:
            position = self.parameter_position(call, parameter_name, fallback)
            storage = self.argument_storage(site, position)
            reference_key = self.argument_reference_key(site, position)
            variables.append(
                EventVariableRegistration(
                    role=role,
                    argument_position=position,
                    parameter=self.parameter_name(call, position) or parameter_name,
                    written=self.written_argument(site, position),
                    reference_key=reference_key,
                    storage=None if storage is None else storage.identity,
                    field_offset=FieldPath() if storage is None else storage.field_offset,
                    datatype=self.argument_datatype(site, position),
                    const=False if storage is None else storage.const,
                    state=None if storage is None else storage.state,
                    writable=False if storage is None else storage.writable,
                    alias_depth=0 if storage is None else len(storage.alias_chain),
                )
            )
        object_registration = next(
            (variable for variable in variables if variable.role is EventVariableRole.OBJECT),
            None,
        )
        fact = EventDefinitionFact(
            call=call,
            condition_name=name_fact,
            event_object_reference_key=None if object_registration is None else object_registration.reference_key,
            event_object_storage=None if object_registration is None else object_registration.storage,
            variables=tuple(variables),
        )
        self.event_definitions.append(fact)
        self.add_relationship(
            call=call,
            domain="event",
            kind=SemanticRelationshipKind.REGISTRATION,
            operation="event-definition",
            subject="event-object",
            argument_position=object_registration.argument_position if object_registration is not None else None,
            target_key=fact.event_object_reference_key,
            storage=fact.event_object_storage,
            field_offset=FieldPath() if object_registration is None else object_registration.field_offset,
            related_keys=tuple(variable.reference_key for variable in variables if variable.reference_key is not None),
        )
        for variable in variables:
            self.add_relationship(
                call=call,
                domain="event",
                kind=SemanticRelationshipKind.REGISTRATION,
                operation="event-definition",
                subject=variable.role.value,
                argument_position=variable.argument_position,
                target_key=variable.reference_key,
                storage=variable.storage,
                field_offset=variable.field_offset,
            )
        self._build_event_registration_fact(site, name_fact)

    def _build_event_registration_fact(
        self,
        site: SemanticCallSite,
        name_fact: EventConditionNameFact,
    ) -> None:
        call = site.call
        name = name_fact.name
        key = name if name is not None else None
        previous = next(
            (
                registration
                for registration in self.event_registrations
                if key is not None and registration.registration_key == key
            ),
            None,
        )
        duplicate = previous is not None
        fact = EventRegistrationFact(
            call=call,
            name=name,
            registration_key=key,
            condition_name=name_fact,
            duplicate=duplicate,
            first_call=None if previous is None else previous.call,
        )
        self.event_registrations.append(fact)
        if previous is not None:
            self.event_failures.append(
                EventFailureFact(
                    call=call,
                    kind=EventFailureKind.DUPLICATE_REGISTERED_NAME,
                    parameter=name_fact.parameter,
                    argument_position=name_fact.argument_position,
                    value=name,
                    duplicate_of=previous.call,
                    detail="duplicate registered event name is a separate failure",
                )
            )

    def _build_event_definition_constraints(self, site: SemanticCallSite) -> None:
        self._build_event_clamp_facts(site, include_time_filter=True)
        self._build_event_type_constraint(site)
        self._build_event_initial_state(site)
        status_position = self.parameter_position(site.call, "Status", 13)
        time_filter_position = self.parameter_position(site.call, "EventTimeFilter", 8)
        filter_value = self._constraint_raw_int(site, time_filter_position)
        if filter_value is None or filter_value > 0:
            self.event_time_filter_effects.append(
                EventTimeFilterStatusEffectFact(
                    call=site.call,
                    operation="define-event-condition",
                    status_argument_position=status_position,
                    status=EVENT_PENDING_TIME_FILTER_STATUS,
                )
            )

    def _build_event_clamp_facts(
        self,
        site: SemanticCallSite,
        *,
        include_time_filter: bool,
    ) -> None:
        call = site.call
        class_position = self.parameter_position(call, "EventClass")
        severity_position = self.parameter_position(call, "EventSeverity")
        if class_position is not None:
            self._build_class_constraint(site, class_position)
        if severity_position is not None:
            self._build_severity_constraint(site, severity_position)
        if include_time_filter:
            time_filter_position = self.parameter_position(call, "EventTimeFilter")
            if time_filter_position is not None:
                self._build_time_filter_constraint(site, time_filter_position)

    def _constraint_raw_int(self, site: SemanticCallSite, position: int | None) -> int | None:
        if position is None:
            return None
        value = self.resolve_argument_value(site, position)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    def _build_class_constraint(self, site: SemanticCallSite, position: int) -> None:
        raw = self._constraint_raw_int(site, position)
        if raw is None:
            self.event_constraints.append(
                EventValueConstraintFact(
                    call=site.call,
                    kind=EventConstraintKind.CLASS,
                    parameter=self.parameter_name(site.call, position) or "EventClass",
                    argument_position=position,
                    written=self.written_argument(site, position),
                    raw_value=None,
                    effective_value=None,
                    minimum=1,
                    maximum=None,
                    outcome=EventConstraintOutcome.UNKNOWN,
                )
            )
            return
        effective = max(raw, 1)
        clamped = effective != raw
        self.event_constraints.append(
            EventValueConstraintFact(
                call=site.call,
                kind=EventConstraintKind.CLASS,
                parameter=self.parameter_name(site.call, position) or "EventClass",
                argument_position=position,
                written=self.written_argument(site, position),
                raw_value=raw,
                effective_value=effective,
                minimum=1,
                maximum=None,
                outcome=EventConstraintOutcome.CLAMPED if clamped else EventConstraintOutcome.ACCEPTED,
                clamped=clamped,
            )
        )
        self.add_relationship(
            call=site.call,
            domain="event",
            kind=SemanticRelationshipKind.CONSTRAINT,
            operation="event-class",
            subject="class",
            argument_position=position,
            detail=f"class clamps below 1 to 1: {raw} -> {effective}",
        )

    def _build_severity_constraint(self, site: SemanticCallSite, position: int) -> None:
        raw = self._constraint_raw_int(site, position)
        if raw is None:
            self.event_constraints.append(
                EventValueConstraintFact(
                    call=site.call,
                    kind=EventConstraintKind.SEVERITY,
                    parameter=self.parameter_name(site.call, position) or "EventSeverity",
                    argument_position=position,
                    written=self.written_argument(site, position),
                    raw_value=None,
                    effective_value=None,
                    minimum=0,
                    maximum=127,
                    outcome=EventConstraintOutcome.UNKNOWN,
                )
            )
            return
        effective = min(max(raw, 0), 127)
        clamped = effective != raw
        self.event_constraints.append(
            EventValueConstraintFact(
                call=site.call,
                kind=EventConstraintKind.SEVERITY,
                parameter=self.parameter_name(site.call, position) or "EventSeverity",
                argument_position=position,
                written=self.written_argument(site, position),
                raw_value=raw,
                effective_value=effective,
                minimum=0,
                maximum=127,
                outcome=EventConstraintOutcome.CLAMPED if clamped else EventConstraintOutcome.ACCEPTED,
                clamped=clamped,
            )
        )
        self.add_relationship(
            call=site.call,
            domain="event",
            kind=SemanticRelationshipKind.CONSTRAINT,
            operation="event-severity",
            subject="severity",
            argument_position=position,
            detail=f"severity clamps to 0..127: {raw} -> {effective}",
        )

    def _build_time_filter_constraint(self, site: SemanticCallSite, position: int) -> None:
        raw = self._constraint_raw_int(site, position)
        if raw is None:
            self.event_constraints.append(
                EventValueConstraintFact(
                    call=site.call,
                    kind=EventConstraintKind.TIME_FILTER,
                    parameter=self.parameter_name(site.call, position) or "EventTimeFilter",
                    argument_position=position,
                    written=self.written_argument(site, position),
                    raw_value=None,
                    effective_value=None,
                    minimum=0,
                    maximum=EVENT_TIME_FILTER_LIMIT_SECONDS,
                    outcome=EventConstraintOutcome.UNKNOWN,
                    unit="seconds",
                    converted_unit="milliseconds",
                )
            )
            return
        accepted = 0 <= raw <= EVENT_TIME_FILTER_LIMIT_SECONDS
        self.event_constraints.append(
            EventValueConstraintFact(
                call=site.call,
                kind=EventConstraintKind.TIME_FILTER,
                parameter=self.parameter_name(site.call, position) or "EventTimeFilter",
                argument_position=position,
                written=self.written_argument(site, position),
                raw_value=raw,
                effective_value=raw if accepted else None,
                minimum=0,
                maximum=EVENT_TIME_FILTER_LIMIT_SECONDS,
                outcome=EventConstraintOutcome.ACCEPTED if accepted else EventConstraintOutcome.INVALID,
                unit="seconds",
                converted_value=raw * 1000 if accepted else None,
                converted_unit="milliseconds",
            )
        )
        if not accepted:
            self.event_failures.append(
                EventFailureFact(
                    call=site.call,
                    kind=EventFailureKind.INVALID_TIME_FILTER,
                    parameter=self.parameter_name(site.call, position) or "EventTimeFilter",
                    argument_position=position,
                    value=raw,
                    detail="time filter is 0 through 3600 seconds",
                )
            )
        self.add_relationship(
            call=site.call,
            domain="event",
            kind=SemanticRelationshipKind.CONSTRAINT,
            operation="event-time-filter",
            subject="time-filter",
            argument_position=position,
            detail=f"time filter {raw} seconds -> {raw * 1000 if accepted else 'invalid'} milliseconds",
        )

    def _build_event_type_constraint(self, site: SemanticCallSite) -> None:
        call = site.call
        position = self.parameter_position(call, "EventType")
        if position is None:
            return
        raw = self._constraint_raw_int(site, position)
        if raw is None:
            self.event_constraints.append(
                EventValueConstraintFact(
                    call=call,
                    kind=EventConstraintKind.EVENT_TYPE,
                    parameter=self.parameter_name(call, position) or "EventType",
                    argument_position=position,
                    written=self.written_argument(site, position),
                    raw_value=None,
                    effective_value=None,
                    minimum=1,
                    maximum=6,
                    outcome=EventConstraintOutcome.UNKNOWN,
                )
            )
            return
        accepted = 1 <= raw <= 6
        self.event_constraints.append(
            EventValueConstraintFact(
                call=call,
                kind=EventConstraintKind.EVENT_TYPE,
                parameter=self.parameter_name(call, position) or "EventType",
                argument_position=position,
                written=self.written_argument(site, position),
                raw_value=raw,
                effective_value=raw if accepted else None,
                minimum=1,
                maximum=6,
                outcome=EventConstraintOutcome.ACCEPTED if accepted else EventConstraintOutcome.INVALID,
            )
        )
        if not accepted:
            self.event_failures.append(
                EventFailureFact(
                    call=call,
                    kind=EventFailureKind.INVALID_EVENT_TYPE,
                    parameter=self.parameter_name(call, position) or "EventType",
                    argument_position=position,
                    value=raw,
                    detail="event type accepts 1 through 6",
                )
            )
        self.add_relationship(
            call=call,
            domain="event",
            kind=SemanticRelationshipKind.CONSTRAINT,
            operation="event-type",
            subject="event-type",
            argument_position=position,
            detail=f"event type accepts 1..6: {raw}",
        )

    def _build_event_initial_state(self, site: SemanticCallSite) -> None:
        call = site.call
        position = self.parameter_position(call, "EventState")
        if position is None:
            return
        raw = self._constraint_raw_int(site, position)
        if raw is None:
            self.event_constraints.append(
                EventValueConstraintFact(
                    call=call,
                    kind=EventConstraintKind.INITIAL_STATE,
                    parameter=self.parameter_name(call, position) or "EventState",
                    argument_position=position,
                    written=self.written_argument(site, position),
                    raw_value=None,
                    effective_value=None,
                    minimum=1,
                    maximum=6,
                    outcome=EventConstraintOutcome.UNKNOWN,
                    coerced=False,
                )
            )
            return
        valid = 1 <= raw <= 6
        effective = raw if valid else 2
        self.event_constraints.append(
            EventValueConstraintFact(
                call=call,
                kind=EventConstraintKind.INITIAL_STATE,
                parameter=self.parameter_name(call, position) or "EventState",
                argument_position=position,
                written=self.written_argument(site, position),
                raw_value=raw,
                effective_value=effective,
                minimum=1,
                maximum=6,
                outcome=EventConstraintOutcome.ACCEPTED if valid else EventConstraintOutcome.COERCED,
                coerced=not valid,
            )
        )
        self.add_relationship(
            call=call,
            domain="event",
            kind=SemanticRelationshipKind.CONSTRAINT,
            operation="event-initial-state",
            subject="state",
            argument_position=position,
            detail=f"invalid initial state becomes 2: {raw} -> {effective}",
        )

    def _build_trigger_fact(self, site: SemanticCallSite) -> None:
        call = site.call
        action_position = self.parameter_position(call, "EventAction", 8)
        type_position = self.parameter_position(call, "EventType", 6)
        action_raw = self._constraint_raw_int(site, action_position)
        type_raw = self._constraint_raw_int(site, type_position)
        action, action_valid, missing_behavior = _classify_trigger_action(action_raw)
        type_valid = None if type_raw is None else 1 <= type_raw <= 6
        dynamic_allowed = None if type_raw is None else type_raw in {1, 3, 5}
        failure: EventFailureKind | None = None
        if action_valid is False:
            failure = EventFailureKind.INVALID_TRIGGER_ACTION
        elif type_valid is False:
            failure = EventFailureKind.INVALID_EVENT_TYPE
        elif action is EventTriggerAction.ACTIVATE_CREATE and dynamic_allowed is False:
            failure = EventFailureKind.DYNAMIC_EVENT_TYPE_NOT_ALLOWED
        fact = EventTriggerFact(
            call=call,
            action=action,
            action_raw=action_raw,
            action_argument_position=action_position,
            action_valid=action_valid,
            event_type_raw=type_raw,
            event_type_argument_position=type_position,
            event_type_valid=type_valid,
            dynamic_creation_event_type_allowed=dynamic_allowed,
            missing_event_behavior=missing_behavior,
            missing_event_allowed_without_error=True
            if action in {EventTriggerAction.DEACTIVATE, EventTriggerAction.ACKNOWLEDGE}
            else None,
            failure=failure,
        )
        self.event_triggers.append(fact)
        if failure is not None:
            parameter = (
                self.parameter_name(call, action_position)
                if failure is EventFailureKind.INVALID_TRIGGER_ACTION
                else self.parameter_name(call, type_position)
            )
            position = action_position if failure is EventFailureKind.INVALID_TRIGGER_ACTION else type_position
            value = action_raw if failure is EventFailureKind.INVALID_TRIGGER_ACTION else type_raw
            self.event_failures.append(
                EventFailureFact(
                    call=call,
                    kind=failure,
                    parameter=parameter,
                    argument_position=position,
                    value=value,
                )
            )
        self.add_relationship(
            call=call,
            domain="event",
            kind=SemanticRelationshipKind.CONSTRAINT,
            operation="trigger-event",
            subject="action",
            argument_position=action_position,
            detail=f"trigger action {action.value}, dynamic event type allowed={dynamic_allowed}",
        )
        if type_raw is not None:
            self.event_constraints.append(
                EventValueConstraintFact(
                    call=call,
                    kind=EventConstraintKind.EVENT_TYPE,
                    parameter=self.parameter_name(call, type_position) or "EventType",
                    argument_position=type_position,
                    written=self.written_argument(site, type_position),
                    raw_value=type_raw,
                    effective_value=type_raw if type_valid else None,
                    minimum=1,
                    maximum=6,
                    outcome=EventConstraintOutcome.ACCEPTED if type_valid else EventConstraintOutcome.INVALID,
                )
            )

    def _build_event_object_call(self, site: SemanticCallSite, target: str) -> None:
        call = site.call
        object_position = self.parameter_position(call, "EventObject", 1)
        object_key = self.argument_reference_key(site, object_position)
        object_storage = self.argument_storage(site, object_position)
        object_identity = None if object_storage is None else object_storage.identity
        definition = self._find_event_definition(object_key, object_identity)
        operation = (
            EventObjectOperation.CONDITION_CHANGE
            if target == "eventconditionchange"
            else EventObjectOperation.RESET_DELAY
        )
        accesses = self._event_object_accesses(definition, operation)
        fact = EventObjectCallFact(
            call=call,
            operation=operation,
            event_object_reference_key=object_key,
            event_object_storage=object_identity,
            definition_call=None if definition is None else definition.call,
            definition_name=None if definition is None else definition.condition_name.name,
            accesses=accesses,
        )
        self.event_object_calls.append(fact)
        if definition is not None:
            self.add_relationship(
                call=call,
                domain="event",
                kind=SemanticRelationshipKind.RESOLUTION,
                operation=operation.value,
                subject="event-object",
                argument_position=object_position,
                target_key=object_key,
                storage=object_identity,
                related_keys=tuple(
                    variable.reference_key for variable in definition.variables if variable.reference_key is not None
                ),
                detail="later call linked through the event object",
            )
        for access in accesses:
            self.add_relationship(
                call=call,
                domain="event",
                kind=SemanticRelationshipKind.READ
                if access.access is EventVariableAccessKind.READ
                else SemanticRelationshipKind.WRITE,
                operation=operation.value,
                subject=access.role.value,
                target_key=access.target_key,
                storage=access.storage,
                field_offset=access.field_offset,
                detail="registered event variable accessed through the event object without naming it",
            )
        status_position = self.parameter_position(call, "Status", 2)
        self.event_time_filter_effects.append(
            EventTimeFilterStatusEffectFact(
                call=call,
                operation=operation.value,
                status_argument_position=status_position,
                status=EVENT_PENDING_TIME_FILTER_STATUS,
            )
        )

    def _find_event_definition(
        self,
        object_key: str | None,
        object_storage: StorageIdentity | None,
    ) -> EventDefinitionFact | None:
        if object_storage is not None:
            for definition in self.event_definitions:
                if definition.event_object_storage == object_storage:
                    return definition
            return None
        if object_key is None:
            return None
        matches = [
            definition for definition in self.event_definitions if definition.event_object_reference_key == object_key
        ]
        if len(matches) == 1:
            return matches[0]
        return None

    @staticmethod
    def _event_object_accesses(
        definition: EventDefinitionFact | None,
        operation: EventObjectOperation,
    ) -> tuple[EventHiddenVariableAccess, ...]:
        if definition is None or operation is not EventObjectOperation.CONDITION_CHANGE:
            return ()
        specifications = (
            (EventVariableRole.MONITORED, EventVariableAccessKind.READ),
            (EventVariableRole.OLD_MONITORED, EventVariableAccessKind.READ),
            (EventVariableRole.OLD_MONITORED, EventVariableAccessKind.UPDATE),
            (EventVariableRole.STATE, EventVariableAccessKind.READ),
            (EventVariableRole.STATE, EventVariableAccessKind.UPDATE),
            (EventVariableRole.TRANSITION_TIME, EventVariableAccessKind.UPDATE),
            (EventVariableRole.TEXT, EventVariableAccessKind.READ),
        )
        accesses: list[EventHiddenVariableAccess] = []
        for role, access in specifications:
            variable = definition.variable(role)
            if variable is None:
                continue
            accesses.append(
                EventHiddenVariableAccess(
                    role=role,
                    access=access,
                    target_key=variable.reference_key,
                    storage=variable.storage,
                    field_offset=variable.field_offset,
                )
            )
        return tuple(accesses)

    def build_interactors(self, units: Sequence[SemanticUnitContext]) -> None:
        for unit in units:
            for event in walk(unit.program_code):
                node = event.node
                if not isinstance(node, InteractObject):
                    continue
                module_path = _module_path_for_parents(event.parents, unit.program)
                fact = self._build_interactor_fact(unit, node, module_path)
                self.interactor_properties.append(fact)

    def _build_interactor_fact(
        self,
        unit: SemanticUnitContext,
        obj: InteractObject,
        module_path: tuple[str, ...],
    ) -> InteractorEventPropertiesFact:
        role_by_name = {
            fold_identifier("Event_Text_"): EventPropertyRole.TEXT,
            fold_identifier("Event_Tag_"): EventPropertyRole.TAG,
            fold_identifier("Event_Severity_"): EventPropertyRole.SEVERITY,
            fold_identifier("Event_Class_"): EventPropertyRole.CLASS,
        }
        native_order = (
            EventPropertyRole.TEXT,
            EventPropertyRole.TAG,
            EventPropertyRole.SEVERITY,
            EventPropertyRole.CLASS,
        )
        found: dict[EventPropertyRole, InteractorEventPropertyFact] = {}
        for typed in typed_interactor_properties(obj):
            role = role_by_name.get(fold_identifier(typed.name))
            if role is None or role in found:
                continue
            raw_value = typed.value
            literal = _unwrap_literal(raw_value) if raw_value is not None else None
            if raw_value is None:
                value_kind = "flag"
            elif literal is not None:
                value_kind = "literal"
            else:
                value_kind = "expression"
            datatype = None if typed.spec is None or typed.spec.datatype is None else typed.spec.datatype.value
            found[role] = InteractorEventPropertyFact(
                role=role,
                name=typed.name,
                datatype=datatype,
                value=literal,
                value_kind=value_kind,
                written=str(literal) if literal is not None else None,
                span=typed.clause.span,
            )
        properties = tuple(found[role] for role in native_order if role in found)
        missing = tuple(role for role in native_order if role not in found)
        if not properties:
            presence = EventGroupPresence.NONE
        elif missing:
            presence = EventGroupPresence.PARTIAL
        else:
            presence = EventGroupPresence.COMPLETE
        return InteractorEventPropertiesFact(
            owner=unit.owner,
            program=unit.program,
            source=unit.source,
            file=unit.file,
            library=unit.library,
            module_path=module_path,
            interact_type=obj.type,
            span=obj.span,
            presence=presence,
            properties=properties,
            missing_roles=missing,
        )

    def _layout_read_entries(
        self,
        reads: Sequence[JournalCallLayoutFact],
    ) -> tuple[
        list[tuple[int, JournalCallLayoutFact, JournalIdentity, JournalTag]],
        dict[
            bytes,
            tuple[
                dict[tuple[str, str], list[int]],
                dict[StorageIdentity, list[int]],
                list[int],
                list[int],
            ],
        ],
    ]:
        read_entries: list[tuple[int, JournalCallLayoutFact, JournalIdentity, JournalTag]] = []
        reads_by_tag: dict[bytes, list[int]] = {}
        for index, read in enumerate(reads):
            tag = self.tag_by_call.get(_layout_call_key(read))
            if tag is None:
                continue
            read_entries.append((index, read, self._canonical_journal_identity(read.journal), tag))
            reads_by_tag.setdefault(tag.key, []).append(len(read_entries) - 1)
        buckets_by_tag: dict[
            bytes,
            tuple[
                dict[tuple[str, str], list[int]],
                dict[StorageIdentity, list[int]],
                list[int],
                list[int],
            ],
        ] = {}
        for tag_key, entry_indices in reads_by_tag.items():
            explicit: dict[tuple[str, str], list[int]] = {}
            channel: dict[StorageIdentity, list[int]] = {}
            no_channel: list[int] = []
            for entry_index in entry_indices:
                _read_index, _read, identity, _tag = read_entries[entry_index]
                if (
                    identity.has_journal_name
                    and identity.journal_node is not None
                    and identity.journal_name is not None
                ):
                    explicit.setdefault((identity.journal_node, identity.journal_name), []).append(entry_index)
                if identity.channel_storage is not None:
                    channel.setdefault(identity.channel_storage, []).append(entry_index)
                else:
                    no_channel.append(entry_index)
            buckets_by_tag[tag_key] = (explicit, channel, no_channel, entry_indices)
        return read_entries, buckets_by_tag

    @staticmethod
    def _layout_candidate_indices(
        write_identity: JournalIdentity,
        read_entries: Sequence[tuple[int, JournalCallLayoutFact, JournalIdentity, JournalTag]],
        bucket: tuple[
            dict[tuple[str, str], list[int]],
            dict[StorageIdentity, list[int]],
            list[int],
            list[int],
        ],
    ) -> list[int]:
        explicit, channel, no_channel, entry_indices = bucket
        candidates: list[int] = []
        if write_identity.has_journal_name:
            journal_node = write_identity.journal_node
            journal_name = write_identity.journal_name
            if journal_node is not None and journal_name is not None:
                candidates.extend(explicit.get((journal_node, journal_name), ()))
            if write_identity.channel_storage is not None:
                candidates.extend(
                    entry_index
                    for entry_index in channel.get(write_identity.channel_storage, ())
                    if not read_entries[entry_index][2].has_journal_name
                )
                candidates.extend(
                    entry_index for entry_index in no_channel if not read_entries[entry_index][2].has_journal_name
                )
            else:
                candidates.extend(
                    entry_index for entry_index in entry_indices if not read_entries[entry_index][2].has_journal_name
                )
        elif write_identity.channel_storage is not None:
            candidates.extend(channel.get(write_identity.channel_storage, ()))
            candidates.extend(no_channel)
        else:
            candidates.extend(entry_indices)
        return sorted(set(candidates))

    def build_layout_comparisons(self) -> None:
        writes = [fact for fact in self.journal_layouts if fact.role is JournalLayoutRole.WRITE_ENTRY]
        reads = [
            fact
            for fact in self.journal_layouts
            if fact.role in {JournalLayoutRole.READ_DESTINATION, JournalLayoutRole.FILTERED_DESTINATION}
        ]
        read_entries, buckets_by_tag = self._layout_read_entries(reads)
        for write in writes:
            tag = self.tag_by_call.get(_layout_call_key(write))
            if tag is None:
                continue
            bucket = buckets_by_tag.get(tag.key)
            if bucket is None:
                continue
            write_identity = self._canonical_journal_identity(write.journal)
            for entry_index in self._layout_candidate_indices(write_identity, read_entries, bucket):
                _read_index, read, read_identity, _read_tag = read_entries[entry_index]
                association = _associate_journals(write_identity, read_identity, tag)
                if association.status is JournalAssociationStatus.DIFFERENT:
                    continue
                if association.status is JournalAssociationStatus.UNRESOLVED:
                    compatibility = JournalLayoutCompatibility(
                        left=write.layout,
                        right=read.layout,
                        status=JournalLayoutStatus.UNRESOLVED,
                        mismatch=JournalLayoutMismatch.UNRESOLVED,
                    )
                else:
                    compatibility = compare_journal_layouts(write.layout, read.layout)
                self.journal_layout_comparisons.append(
                    JournalLayoutComparisonFact(
                        write_call=write.call,
                        read_call=read.call,
                        write_argument_position=write.argument_position,
                        read_argument_position=read.argument_position,
                        tag=tag,
                        compatibility=compatibility,
                        association=association,
                    )
                )

    def finalize(self) -> SemanticFacts:
        self.build_layout_comparisons()
        journal = JournalFacts(
            layouts=tuple(self.journal_layouts),
            layout_comparisons=tuple(self.journal_layout_comparisons),
            tags=tuple(self.journal_tags),
            tag_indices=tuple(self.journal_tag_indices),
            filtered_reads=tuple(self.journal_filtered_reads),
            channel_effects=tuple(self.journal_channel_effects),
            actions=tuple(self.journal_actions),
            effects=tuple(self.journal_effects),
        )
        event = EventFacts(
            names=tuple(self.event_names),
            registrations=tuple(self.event_registrations),
            definitions=tuple(self.event_definitions),
            constraints=tuple(self.event_constraints),
            triggers=tuple(self.event_triggers),
            object_calls=tuple(self.event_object_calls),
            failures=tuple(self.event_failures),
            pending_time_filter_status=EVENT_PENDING_TIME_FILTER_STATUS,
            time_filter_status_effects=tuple(self.event_time_filter_effects),
            interactor_properties=tuple(self.interactor_properties),
            queue_layout=EVENT_QUEUE_OUTPUT_LAYOUT,
            queue_outputs=tuple(self.event_queue_outputs),
        )
        unique: dict[tuple[object, ...], SemanticCallRelationship] = {}
        for relationship in self.relationships:
            key = (
                relationship.call.owner,
                relationship.call.source,
                relationship.call.offset,
                relationship.call.name,
                relationship.call.instance_path,
                relationship.domain,
                relationship.kind.value,
                relationship.operation,
                relationship.subject,
                relationship.argument_position,
                relationship.target_key,
                relationship.detail,
            )
            unique.setdefault(key, relationship)
        ordered = tuple(
            sorted(
                unique.values(),
                key=lambda relationship: (
                    relationship.call.owner,
                    relationship.call.offset,
                    relationship.call.instance_path,
                    relationship.domain,
                    relationship.kind.value,
                    relationship.operation,
                    relationship.subject or "",
                    relationship.argument_position or 0,
                    relationship.target_key or "",
                ),
            )
        )
        return SemanticFacts(
            journal=journal,
            event=event,
            relationships=ordered,
            instance_calls=tuple(self.instance_calls),
        )


def _classify_trigger_action(raw: int | None) -> tuple[EventTriggerAction, bool | None, EventMissingBehavior]:
    if raw is None:
        return EventTriggerAction.INVALID, None, EventMissingBehavior.UNKNOWN
    if raw == 1:
        return EventTriggerAction.ACTIVATE_CREATE, True, EventMissingBehavior.CREATE
    if raw == 2:
        return EventTriggerAction.DEACTIVATE, True, EventMissingBehavior.NO_ERROR
    if raw == 3:
        return EventTriggerAction.ACKNOWLEDGE, True, EventMissingBehavior.NO_ERROR
    return EventTriggerAction.INVALID, False, EventMissingBehavior.UNKNOWN


def build_semantic_facts(
    *,
    units: Sequence[SemanticUnitContext],
    call_sites: Sequence[SemanticCallSite],
    definitions: Sequence[ResolvedDefinition],
    instance_calls: Sequence[ResolvedCall] = (),
    expanded_code_blocks: Sequence[tuple[str, tuple[str, ...], ModuleCode]] = (),
) -> SemanticFacts:
    """Build all journal and event facts from resolved call sites."""
    builder = _FactBuilder.create(units, definitions, expanded_code_blocks)
    builder.instance_calls.extend(instance_calls)
    ordered_sites = sorted(
        call_sites,
        key=lambda site: (
            site.call.owner,
            site.call.offset,
            site.call.name,
            site.call.source,
            site.call.instance_path,
        ),
    )
    for site in ordered_sites:
        builder.build_journal(site)
        builder.build_event(site)
    builder.build_interactors(units)
    return builder.finalize()
