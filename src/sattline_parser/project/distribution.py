"""Distribution companion parsing and companion-path resolution.

A distribution companion (``.p`` draft, ``.q`` official) records the systems a
unit is sent to. The file is a small nested structure of named groups::

    DistributionData
     ( Version "Distributiondata version 1.0" )
    SourceCodeSystems
     (  )
    ExecutingSystems
     ( Controller
        ( Name "172.18.0.1"
          Download ShortStopReconfig ) )

Parsing is split into two stages. The syntax stage tokenises and reads the
nested named groups, preserving every section, repeated section, unknown
section, scalar, and child group exactly as written. The consistency stage
recognises target roles and kinds, computes written and effective download
values from the version family and target kind, keeps every owner declaration,
and records facts for unrecognised or ambiguous content without choosing an
owner or applying lint policy.

A companion that is not structurally well formed raises
:class:`DistributionParseError`; an unknown section, repeated section, or
unrecognised target kind is preserved and reported in ``facts`` instead.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import Path

from ._lines import line_break_length
from .formats import (
    ALL_DISTRIBUTION_EXTENSIONS,
    CompanionIndex,
    CompanionReadError,
    decode_companion_bytes,
    distribution_extensions_for_code,
    find_companion_beside,
    read_bounded_companion_file,
)
from .identity import resolved_is_within
from .models import (
    DistributionData,
    DistributionDownloadSetting,
    DistributionFact,
    DistributionFactKind,
    DistributionGroup,
    DistributionMessage,
    DistributionScalar,
    DistributionSection,
    DistributionSectionKind,
    DistributionSystemKind,
    DistributionTarget,
    DistributionTargetRole,
    DistributionVersionFamily,
    LoadMode,
)
from .source_proof import SourceSnapshot

#: A distribution companion is a small configuration blob, not data. A larger
#: file is refused before it is read, so a pathological companion cannot become
#: a memory vector.
MAX_DISTRIBUTION_COMPANION_BYTES = 1 << 20

#: Native system names are delivered into a fixed 32-byte field.
MAX_SYSTEM_NAME_BYTES = 32

#: Named settings accepted by the named-settings version family, folded.
_NAMED_SETTINGS: dict[str, DistributionDownloadSetting] = {
    setting.value.casefold(): setting for setting in DistributionDownloadSetting
}

_VERSION_MAJOR_RE = re.compile(r"version\s+(\d+)(?:\.\d+)?", re.IGNORECASE)
_BOOLEAN_TRUE = frozenset({"true", "1"})
_BOOLEAN_FALSE = frozenset({"false", "0"})

__all__ = [
    "MAX_DISTRIBUTION_COMPANION_BYTES",
    "MAX_SYSTEM_NAME_BYTES",
    "DistributionParseError",
    "parse_distribution_file",
    "parse_distribution_syntax",
    "parse_distribution_text",
    "resolve_distribution_companion_path",
]


class DistributionParseError(ValueError):
    """A distribution companion does not match the expected structure."""

    def __init__(self, message: str, *, line: int, column: int) -> None:
        self.message = message
        self.line = line
        self.column = column
        super().__init__(f"{message} at {line}:{column}")

    def __reduce__(self) -> tuple[object, tuple[object, ...]]:
        """Preserve the position fields across pickling."""
        return (_rebuild_distribution_error, (self.message, self.line, self.column))


def _rebuild_distribution_error(message: str, line: int, column: int) -> DistributionParseError:
    return DistributionParseError(message, line=line, column=column)


@dataclass(frozen=True, slots=True)
class _Token:
    """A word, a quoted string, or one parenthesis."""

    text: str
    kind: str  # "word" | "string" | "(" | ")"
    line: int
    column: int


@dataclass(frozen=True, slots=True)
class _Group:
    """A named group: ``Name ( item* )``."""

    name: str
    items: tuple[_Token | _Group, ...]
    line: int
    column: int


_WORD_STOP = frozenset(' \t\r\n\f"()')


def _read_string(text: str, index: int, line: int, column: int) -> tuple[_Token, int, int, int]:
    """Read one quoted string, treating a doubled quote as an escaped quote."""
    start_line, start_column = line, column
    index += 1
    column += 1
    parts: list[str] = []
    while True:
        if index >= len(text) or line_break_length(text, index):
            raise DistributionParseError("unterminated string", line=start_line, column=start_column)
        char = text[index]
        if char == '"':
            if index + 1 < len(text) and text[index + 1] == '"':
                parts.append('"')
                index += 2
                column += 2
                continue
            return _Token("".join(parts), "string", start_line, start_column), index + 1, line, column + 1
        parts.append(char)
        index += 1
        column += 1


def _read_word(text: str, index: int, line: int, column: int) -> tuple[_Token, int, int, int]:
    """Read one bare word, up to whitespace, a quote, or a parenthesis."""
    start = index
    start_column = column
    while index < len(text) and text[index] not in _WORD_STOP:
        index += 1
        column += 1
    return _Token(text[start:index], "word", line, start_column), index, line, column


def _tokenize(text: str) -> tuple[_Token, ...]:
    """Split the companion into words, quoted strings, and parentheses."""
    tokens: list[_Token] = []
    index = 0
    line = 1
    column = 1
    length = len(text)
    while index < length:
        char = text[index]
        line_break = line_break_length(text, index)
        if line_break:
            index += line_break
            line += 1
            column = 1
            continue
        if char in " \t\f":
            index += 1
            column += 1
            continue
        if char in "()":
            tokens.append(_Token(char, char, line, column))
            index += 1
            column += 1
            continue
        if char == '"':
            token, index, line, column = _read_string(text, index, line, column)
        else:
            token, index, line, column = _read_word(text, index, line, column)
        tokens.append(token)
    return tuple(tokens)


#: Companion nesting is capped so a pathological input becomes a structured
#: error instead of a ``RecursionError``.
_MAX_NESTING_DEPTH = 32


def _parse_groups(tokens: tuple[_Token, ...]) -> tuple[_Group, ...]:
    """Parse the top-level named groups, rejecting stray tokens."""
    groups: list[_Group] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.kind == ")":
            raise DistributionParseError("unmatched ')'", line=token.line, column=token.column)
        if token.kind != "word":
            raise DistributionParseError(
                f"expected a group name, found {token.kind}", line=token.line, column=token.column
            )
        opener = tokens[index + 1] if index + 1 < len(tokens) else None
        if opener is None or opener.kind != "(":
            raise DistributionParseError(f"expected '(' after {token.text!r}", line=token.line, column=token.column)
        items, index = _parse_items(tokens, index + 2, opened=opener, depth=0)
        groups.append(_Group(token.text, items, token.line, token.column))
    return tuple(groups)


def _parse_items(
    tokens: tuple[_Token, ...],
    index: int,
    *,
    opened: _Token,
    depth: int,
) -> tuple[tuple[_Token | _Group, ...], int]:
    """Parse the body of one group: words, strings, and nested groups."""
    if depth > _MAX_NESTING_DEPTH:
        raise DistributionParseError(
            f"companion nesting is deeper than {_MAX_NESTING_DEPTH} levels",
            line=opened.line,
            column=opened.column,
        )
    items: list[_Token | _Group] = []
    while index < len(tokens):
        token = tokens[index]
        if token.kind == ")":
            return tuple(items), index + 1
        if token.kind != "word":
            items.append(token)
            index += 1
            continue
        follower = tokens[index + 1] if index + 1 < len(tokens) else None
        if follower is not None and follower.kind == "(":
            nested, index = _parse_items(tokens, index + 2, opened=follower, depth=depth + 1)
            items.append(_Group(token.text, nested, token.line, token.column))
            continue
        items.append(token)
        index += 1
    raise DistributionParseError(
        "missing ')' for an open group",
        line=opened.line,
        column=opened.column,
    )


def _to_syntax_group(group: _Group) -> DistributionGroup:
    """Convert one parsed internal group into its public syntax model."""
    items: list[DistributionScalar | DistributionGroup] = []
    for item in group.items:
        if isinstance(item, _Group):
            items.append(_to_syntax_group(item))
        else:
            items.append(
                DistributionScalar(
                    text=item.text,
                    quoted=item.kind == "string",
                    line=item.line,
                    column=item.column,
                )
            )
    return DistributionGroup(name=group.name, items=tuple(items), line=group.line, column=group.column)


def parse_distribution_syntax(text: str) -> tuple[DistributionGroup, ...]:
    """Parse *text* into its top-level syntax groups without semantic analysis.

    The syntax stage is independent of consistency: every section, repeated
    section, unknown section, scalar, and nested group is preserved exactly.
    """
    return tuple(_to_syntax_group(group) for group in _parse_groups(_tokenize(text)))


def _key_value_pairs(group: _Group) -> tuple[tuple[str, str, _Token], ...]:
    """Read a group body as ``Key Value`` pairs, in file order.

    Every key is a bare word and every value is one word or one quoted string.
    A nested group or an unpaired key means the file does not match the format,
    so it is reported instead of being skipped.
    """
    pairs: list[tuple[str, str, _Token]] = []
    index = 0
    items = group.items
    while index < len(items):
        key = items[index]
        if isinstance(key, _Group):
            raise DistributionParseError(
                f"expected a key in {group.name!r}",
                line=key.line,
                column=key.column,
            )
        if key.kind != "word":
            raise DistributionParseError(
                f"expected a key in {group.name!r}",
                line=key.line,
                column=key.column,
            )
        value = items[index + 1] if index + 1 < len(items) else None
        if value is None:
            raise DistributionParseError(f"key {key.text!r} has no value", line=key.line, column=key.column)
        if isinstance(value, _Group):
            raise DistributionParseError(
                f"key {key.text!r} must have one scalar value",
                line=value.line,
                column=value.column,
            )
        pairs.append((key.text, value.text, key))
        index += 2
    return tuple(pairs)


def _parse_version(section: _Group) -> str:
    """Read the single ``Version`` declaration of a ``DistributionData`` section."""
    pairs = _key_value_pairs(section)
    version: str | None = None
    for key, value, token in pairs:
        if key.casefold() != "version":
            raise DistributionParseError(f"unknown DistributionData key {key!r}", line=token.line, column=token.column)
        if version is not None:
            raise DistributionParseError(
                "DistributionData must declare exactly one Version",
                line=token.line,
                column=token.column,
            )
        version = value
    if version is None:
        raise DistributionParseError(
            "DistributionData must declare exactly one Version",
            line=section.line,
            column=section.column,
        )
    return version


def _parse_target(group: _Group, *, section: str, role: DistributionTargetRole) -> DistributionTarget:
    """Read one ``Kind ( Name "..." Attribute Value ... )`` target."""
    pairs = _key_value_pairs(group)
    name: str | None = None
    attributes: list[tuple[str, str]] = []
    seen: set[str] = set()
    for key, value, token in pairs:
        folded = key.casefold()
        if folded in seen:
            raise DistributionParseError(
                f"system {group.name!r} in {section!r} repeats key {key!r}",
                line=token.line,
                column=token.column,
            )
        seen.add(folded)
        if folded == "name":
            name = value
        else:
            attributes.append((key, value))
    if name is None:
        raise DistributionParseError(
            f"system {group.name!r} in {section!r} has no Name", line=group.line, column=group.column
        )
    return DistributionTarget(
        kind=group.name,
        name=name,
        attributes=tuple(attributes),
        role=role,
        line=group.line,
        column=group.column,
    )


def _parse_targets(section: _Group, *, role: DistributionTargetRole) -> tuple[DistributionTarget, ...]:
    """Read one system section into its named targets, preserving file order."""
    targets: list[DistributionTarget] = []
    for item in section.items:
        if not isinstance(item, _Group):
            raise DistributionParseError(
                f"expected a system group in {section.name!r}, found {item.text!r}",
                line=item.line,
                column=item.column,
            )
        targets.append(_parse_target(item, section=section.name, role=role))
    return tuple(targets)


def _require_section(groups: tuple[_Group, ...], name: str) -> None:
    """Require at least one section named *name*, compared case-insensitively."""
    if any(group.name.casefold() == name.casefold() for group in groups):
        return
    line = groups[0].line if groups else 1
    column = groups[0].column if groups else 1
    raise DistributionParseError(f"missing {name!r} section", line=line, column=column)


def _family_from_version(version: str) -> DistributionVersionFamily:
    """Infer the download-value family from the header version major number."""
    match = _VERSION_MAJOR_RE.search(version)
    if match is None:
        return DistributionVersionFamily.UNKNOWN
    digits = match.group(1)
    if len(digits) > 32:
        return DistributionVersionFamily.UNKNOWN
    try:
        major = int(digits)
    except (ValueError, OverflowError):
        return DistributionVersionFamily.UNKNOWN
    if major == 1:
        return DistributionVersionFamily.NAMED_SETTINGS
    if major == 2:
        return DistributionVersionFamily.BOOLEAN
    return DistributionVersionFamily.UNKNOWN


def _resolve_family(
    version: str,
    override: DistributionVersionFamily | str | None,
) -> DistributionVersionFamily:
    """Resolve an explicit version family or infer it from the version string."""
    if override is None:
        return _family_from_version(version)
    if isinstance(override, DistributionVersionFamily):
        return override
    folded = override.casefold()
    aliases = {
        "named": DistributionVersionFamily.NAMED_SETTINGS,
        "named-settings": DistributionVersionFamily.NAMED_SETTINGS,
        "version-1": DistributionVersionFamily.NAMED_SETTINGS,
        "1": DistributionVersionFamily.NAMED_SETTINGS,
        "boolean": DistributionVersionFamily.BOOLEAN,
        "bool": DistributionVersionFamily.BOOLEAN,
        "version-2": DistributionVersionFamily.BOOLEAN,
        "2": DistributionVersionFamily.BOOLEAN,
        "unknown": DistributionVersionFamily.UNKNOWN,
    }
    family = aliases.get(folded)
    if family is None:
        raise ValueError(f"unknown distribution version family {override!r}")
    return family


def _no_download_for_kind(kind: DistributionSystemKind) -> DistributionDownloadSetting:
    """The effective no-download setting for one executing target kind."""
    if kind is DistributionSystemKind.CONTROLLER:
        return DistributionDownloadSetting.NO_DOWNLOAD_SHORT_STOP
    return DistributionDownloadSetting.NO_DOWNLOAD_LOW_MEM


_NO_DOWNLOAD_EFFECTIVE: dict[DistributionSystemKind, DistributionDownloadSetting] = {
    DistributionSystemKind.CONTROLLER: DistributionDownloadSetting.NO_DOWNLOAD_SHORT_STOP,
    DistributionSystemKind.OP_STATION: DistributionDownloadSetting.NO_DOWNLOAD_LOW_MEM,
}


def _named_effective_setting(
    kind: DistributionSystemKind,
    setting: DistributionDownloadSetting,
) -> DistributionDownloadSetting:
    """Map one named setting for a target kind.

    The two no-download values are aliases whose effective value depends on the
    target kind: a Controller uses ``NoDownload_ShortStop`` and an OpStation
    uses ``NoDownload_LowMem``. The other three named settings are unchanged.
    """
    if setting not in {
        DistributionDownloadSetting.NO_DOWNLOAD_SHORT_STOP,
        DistributionDownloadSetting.NO_DOWNLOAD_LOW_MEM,
    }:
        return setting
    return _NO_DOWNLOAD_EFFECTIVE.get(kind, setting)


def _add_fact(
    facts: list[DistributionFact],
    kind: DistributionFactKind,
    message: str,
    *,
    line: int,
    column: int,
    section: str | None = None,
    target: str | None = None,
) -> None:
    facts.append(
        DistributionFact(
            kind=kind,
            message=message,
            line=line,
            column=column,
            section=section,
            target=target,
        )
    )


def _effective_omitted() -> DistributionDownloadSetting:
    return DistributionDownloadSetting.NO_DOWNLOAD_SHORT_STOP


def _resolve_named_download(
    target: DistributionTarget,
    raw: str,
    kind: DistributionSystemKind,
    facts: list[DistributionFact],
) -> DistributionTarget:
    setting = _NAMED_SETTINGS.get(raw.casefold())
    if setting is None:
        _add_fact(
            facts,
            DistributionFactKind.UNKNOWN_DOWNLOAD_VALUE,
            f"unknown named Download value {raw!r} for {target.kind} {target.name!r}",
            line=target.line,
            column=target.column,
            target=target.name,
        )
        return target
    effective = _named_effective_setting(kind, setting)
    return replace(
        target,
        effective_download=effective.value,
        effective_download_setting=effective,
    )


def _resolve_boolean_download(
    target: DistributionTarget,
    raw: str,
    kind: DistributionSystemKind,
    facts: list[DistributionFact],
) -> DistributionTarget:
    folded = raw.casefold()
    if folded in _BOOLEAN_TRUE:
        enabled = True
    elif folded in _BOOLEAN_FALSE:
        enabled = False
    else:
        _add_fact(
            facts,
            DistributionFactKind.UNKNOWN_DOWNLOAD_VALUE,
            f"unknown Boolean Download value {raw!r} for {target.kind} {target.name!r}",
            line=target.line,
            column=target.column,
            target=target.name,
        )
        return target
    setting = DistributionDownloadSetting.SHORT_STOP_RECONFIG if enabled else _no_download_for_kind(kind)
    return replace(
        target,
        effective_download=enabled,
        effective_download_setting=setting,
    )


def _resolve_download(
    target: DistributionTarget,
    kind: DistributionSystemKind,
    family: DistributionVersionFamily,
    facts: list[DistributionFact],
) -> DistributionTarget:
    if target.role is not DistributionTargetRole.EXECUTING:
        return target
    raw = target.download
    if raw is None:
        if family is DistributionVersionFamily.UNKNOWN:
            return target
        default_setting = _effective_omitted()
        effective_value: str | bool = (
            default_setting.value if family is DistributionVersionFamily.NAMED_SETTINGS else False
        )
        return replace(
            target,
            effective_download=effective_value,
            effective_download_setting=default_setting,
            download_defaulted=True,
        )
    if family is DistributionVersionFamily.NAMED_SETTINGS:
        return _resolve_named_download(target, raw, kind, facts)
    if family is DistributionVersionFamily.BOOLEAN:
        return _resolve_boolean_download(target, raw, kind, facts)
    return target


def _analyse_target(
    target: DistributionTarget,
    *,
    family: DistributionVersionFamily,
    facts: list[DistributionFact],
) -> DistributionTarget:
    recognised = target.recognised_kind
    if recognised is None:
        role = target.role.value
        _add_fact(
            facts,
            DistributionFactKind.UNRECOGNISED_KIND,
            f"unrecognised {role} system kind {target.kind!r}",
            line=target.line,
            column=target.column,
            target=target.name,
        )
    if not target.name_within_limit:
        _add_fact(
            facts,
            DistributionFactKind.SYSTEM_NAME_TOO_LONG,
            f"system name for {target.kind} {target.name!r} is {target.name_byte_length} bytes, over the 32-byte limit",
            line=target.line,
            column=target.column,
            target=target.name,
        )
    if recognised is None:
        return target
    return _resolve_download(target, recognised, family, facts)


@dataclass(slots=True)
class _RawAnalysis:
    """Intermediate semantic state while the syntax groups are analysed."""

    sections: list[DistributionSection]
    source_targets: tuple[DistributionTarget, ...]
    executing_targets: tuple[DistributionTarget, ...]
    versions: list[str]
    facts: list[DistributionFact]


def _parse_sections(groups: tuple[_Group, ...]) -> _RawAnalysis:
    """Read every top-level section and its raw targets and versions."""
    sections: list[DistributionSection] = []
    source_targets: list[DistributionTarget] = []
    executing_targets: list[DistributionTarget] = []
    versions: list[str] = []
    facts: list[DistributionFact] = []
    seen: set[DistributionSectionKind] = set()
    for group in groups:
        syntax = _to_syntax_group(group)
        kind = DistributionSectionKind.from_name(group.name)
        if kind is not DistributionSectionKind.UNKNOWN:
            if kind in seen:
                _add_fact(
                    facts,
                    DistributionFactKind.DUPLICATE_SECTION,
                    f"repeated {group.name!r} section is preserved",
                    line=group.line,
                    column=group.column,
                    section=group.name,
                )
            seen.add(kind)
        if kind is DistributionSectionKind.DISTRIBUTION_DATA:
            versions.append(_parse_version(group))
            fields = tuple((key, value) for key, value, _token in _key_value_pairs(group))
            sections.append(DistributionSection(group=syntax, kind=kind, fields=fields))
            continue
        if kind is DistributionSectionKind.SOURCE_CODE_SYSTEMS:
            targets = _parse_targets(group, role=DistributionTargetRole.SOURCE_CODE)
            source_targets.extend(targets)
            sections.append(DistributionSection(group=syntax, kind=kind, targets=targets))
            continue
        if kind is DistributionSectionKind.EXECUTING_SYSTEMS:
            targets = _parse_targets(group, role=DistributionTargetRole.EXECUTING)
            executing_targets.extend(targets)
            sections.append(DistributionSection(group=syntax, kind=kind, targets=targets))
            continue
        _add_fact(
            facts,
            DistributionFactKind.UNRECOGNISED_SECTION,
            f"unknown distribution section {group.name!r} is preserved",
            line=group.line,
            column=group.column,
            section=group.name,
        )
        sections.append(DistributionSection(group=syntax, kind=kind))
    return _RawAnalysis(
        sections=sections,
        source_targets=tuple(source_targets),
        executing_targets=tuple(executing_targets),
        versions=versions,
        facts=facts,
    )


def _analyse_targets(
    raw: _RawAnalysis,
    *,
    family: DistributionVersionFamily,
) -> tuple[tuple[DistributionTarget, ...], tuple[DistributionTarget, ...], list[DistributionSection]]:
    """Apply consistency and download semantics to every raw target."""
    facts = raw.facts
    source_analysed = tuple(_analyse_target(target, family=family, facts=facts) for target in raw.source_targets)
    executing_analysed = tuple(_analyse_target(target, family=family, facts=facts) for target in raw.executing_targets)
    source_iter = iter(source_analysed)
    executing_iter = iter(executing_analysed)
    sections: list[DistributionSection] = []
    for section in raw.sections:
        if section.kind is DistributionSectionKind.SOURCE_CODE_SYSTEMS:
            targets = tuple(next(source_iter) for _ in section.targets)
            sections.append(replace(section, targets=targets))
        elif section.kind is DistributionSectionKind.EXECUTING_SYSTEMS:
            targets = tuple(next(executing_iter) for _ in section.targets)
            sections.append(replace(section, targets=targets))
        else:
            sections.append(section)
    return source_analysed, executing_analysed, sections


def _record_multiple_owners(
    owners: tuple[DistributionTarget, ...],
    facts: list[DistributionFact],
) -> None:
    """Record an ambiguity fact when more than one owner is declared."""
    if len(owners) <= 1:
        return
    second = owners[1]
    names = ", ".join(repr(owner.name) for owner in owners)
    _add_fact(
        facts,
        DistributionFactKind.MULTIPLE_OWNERS,
        f"multiple Owner declarations are preserved as an ambiguity: {names}",
        line=second.line,
        column=second.column,
        target=second.name,
    )


def parse_distribution_text(
    text: str,
    *,
    version_family: DistributionVersionFamily | str | None = None,
) -> DistributionData:
    """Parse distribution-companion *text* into a :class:`DistributionData`.

    *version_family* optionally overrides the family inferred from the header
    version. The exact version string stays preserved configuration data.
    """
    groups = _parse_groups(_tokenize(text))
    _require_section(groups, "DistributionData")
    _require_section(groups, "SourceCodeSystems")
    _require_section(groups, "ExecutingSystems")
    raw = _parse_sections(groups)
    version = raw.versions[0]
    family = _resolve_family(version, version_family)
    if family is DistributionVersionFamily.UNKNOWN:
        _add_fact(
            raw.facts,
            DistributionFactKind.UNKNOWN_VERSION_FAMILY,
            f"version {version!r} does not identify a known download-value family",
            line=1,
            column=1,
            section="DistributionData",
        )
    source_targets, executing_targets, sections = _analyse_targets(raw, family=family)
    owners = tuple(target for target in source_targets if target.recognised_kind is DistributionSystemKind.OWNER)
    _record_multiple_owners(owners, raw.facts)
    facts = tuple(sorted(raw.facts, key=lambda fact: (fact.line, fact.column)))
    messages = tuple(DistributionMessage(message=f.message, line=f.line, column=f.column) for f in facts)
    return DistributionData(
        version=version,
        source_code_systems=source_targets,
        executing_systems=executing_targets,
        sections=tuple(sections),
        versions=tuple(raw.versions),
        version_family=family,
        owner_declarations=owners,
        facts=facts,
        messages=messages,
    )


def parse_distribution_file_with_snapshot(
    path: Path | str,
    *,
    version_family: DistributionVersionFamily | str | None = None,
) -> tuple[DistributionData, SourceSnapshot]:
    """Parse one distribution companion, returning its exact source proof."""
    file_path = Path(path)
    if not resolved_is_within(file_path, file_path.parent):
        raise DistributionParseError("companion path escapes its directory", line=1, column=1)
    try:
        raw, snapshot = read_bounded_companion_file(file_path, limit=MAX_DISTRIBUTION_COMPANION_BYTES)
    except CompanionReadError as exc:
        raise DistributionParseError(str(exc), line=1, column=1) from exc
    return parse_distribution_text(decode_companion_bytes(raw), version_family=version_family), snapshot


def parse_distribution_file(
    path: Path | str,
    *,
    version_family: DistributionVersionFamily | str | None = None,
) -> DistributionData:
    """Parse the distribution companion at *path*.

    A companion larger than :data:`MAX_DISTRIBUTION_COMPANION_BYTES` is reported
    as a parse error instead of being read into memory. The file is opened once,
    checked through its descriptor, and read with a hard byte bound.
    """
    distribution, _snapshot = parse_distribution_file_with_snapshot(path, version_family=version_family)
    return distribution


def resolve_distribution_companion_path(
    code_path: Path | str,
    *,
    mode: LoadMode,
    index: CompanionIndex | None = None,
) -> Path | None:
    """Resolve the distribution companion for ``code_path``.

    The companion always sits in the same directory as the code file (a
    ``with_suffix`` substitution, never a root-ordered lookup). ``.x`` code
    resolves only to ``.q`` and ``.s`` code only to ``.p``; a ``.p`` / ``.q``
    input resolves to itself. The stem is compared with the language name
    table, so a companion copied from a case-insensitive filesystem still pairs
    while ``Straße`` never pairs with ``STRASSE``. *index* is the per-load
    directory index that keeps companion resolution to one scan per directory.
    """
    body_path = Path(code_path)
    if body_path.suffix.lower() in ALL_DISTRIBUTION_EXTENSIONS:
        return body_path
    return find_companion_beside(body_path, distribution_extensions_for_code(body_path.suffix, mode), index=index)
