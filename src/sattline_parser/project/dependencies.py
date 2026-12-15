"""Declared dependency entries and their ordered lookup list.

A dependency sidecar is a declaration list, not just a set of names. Raw
entries keep every occurrence, its original line, its source span, its
extracted logical name, its decoded effective name, and the delivered name
after the native destination limit. Known path prefixes are removed before the
library name is validated or resolved. A folded duplicate keeps the position of
its first occurrence.

The effective lookup list keeps one entry per folded delivered name at its
first file position, and lookup walks that effective list in reverse: the last
listed unique dependency has first choice. Loading walks the effective edges
from the end of the list as well, while remaining a separate transitive closure
from direct reference visibility.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.names import fold_identifier

from .unit_names import is_unit_name

__all__ = [
    "MAX_DEPENDENCY_NAME_BYTES",
    "DependencyDeclarations",
    "DependencyEntry",
    "DependencyNameProblem",
    "parse_dependency_text",
]

#: Native dependency entries are delivered into a 100-byte destination.
MAX_DEPENDENCY_NAME_BYTES = 100

#: Known path-list prefixes removed before resolving the library name.
_PATH_SEPARATORS = (":", "/", "\\")
_LIBS_PREFIX = "%LIBS%"


class DependencyNameProblem(StrEnum):
    """A normalization fact about one raw dependency name."""

    UNSAFE = "unsafe"
    OVERLONG = "overlong"


@dataclass(frozen=True, slots=True)
class DependencyEntry:
    """One non-blank line of a dependency sidecar.

    ``text`` is the original line without its terminator. ``span`` points at
    the trimmed entry text inside the decoded sidecar text. ``logical_name`` is
    the extracted library name after path-prefix removal, ``effective_name`` is
    the decoded effective lookup name, and ``delivered_name`` is the name after
    the native 100-byte destination limit. ``folded_name`` folds the delivered
    name for duplicate detection and lookups. ``duplicate`` marks every later
    occurrence of an already seen folded name.
    """

    text: str
    span: SourceSpan
    logical_name: str
    effective_name: str
    delivered_name: str
    folded_name: str
    duplicate: bool = False
    trimmed: bool = False
    truncated: bool = False
    path_prefix: str | None = None
    problem: DependencyNameProblem | None = None

    @property
    def spelling(self) -> str:
        """The extracted logical spelling, without native truncation."""
        return self.logical_name

    @property
    def line(self) -> int:
        """One-based source line of the trimmed entry text."""
        return self.span.line

    @property
    def column(self) -> int:
        """One-based source column where the trimmed entry text starts."""
        return self.span.column

    @property
    def raw_line(self) -> str:
        """The original line text without its terminator."""
        return self.text

    @property
    def is_unsafe(self) -> bool:
        """Whether the delivered name cannot be a bare unit name."""
        return self.problem is DependencyNameProblem.UNSAFE

    @property
    def is_overlong(self) -> bool:
        """No 20-character rule exists; native truncation is recorded separately."""
        return False

    @property
    def is_truncated(self) -> bool:
        """Whether the delivered name was cut at the 100-byte destination."""
        return self.truncated


@dataclass(frozen=True, slots=True)
class DependencyDeclarations:
    """Raw dependency entries plus the effective lookup order.

    ``entries`` preserves every non-blank sidecar line in file order. The
    ``effective`` property keeps one entry per folded delivered name at its
    first file position, and ``lookup_order`` reverses that list so the last
    listed unique dependency is tried first.
    """

    entries: tuple[DependencyEntry, ...] = ()

    @classmethod
    def empty(cls) -> DependencyDeclarations:
        """No declared dependencies."""
        return cls()

    @classmethod
    def from_names(cls, names: tuple[str, ...] | list[str]) -> DependencyDeclarations:
        """Build declarations from bare names, as if each were one line."""
        return parse_dependency_text("\n".join(names))

    @classmethod
    def from_text(cls, text: str) -> DependencyDeclarations:
        """Parse sidecar *text* into raw and effective dependency entries."""
        return parse_dependency_text(text)

    @property
    def spellings(self) -> tuple[str, ...]:
        """Every declared logical spelling, with duplicates, in file order."""
        return tuple(entry.logical_name for entry in self.entries)

    @property
    def effective(self) -> tuple[DependencyEntry, ...]:
        """One entry per folded delivered name at its first file position."""
        return tuple(entry for entry in self.entries if not entry.duplicate)

    @property
    def effective_names(self) -> tuple[str, ...]:
        """The delivered name of each effective dependency, in file order."""
        return tuple(entry.delivered_name for entry in self.effective)

    @property
    def lookup_order(self) -> tuple[DependencyEntry, ...]:
        """Effective entries in lookup order: last listed unique dependency first."""
        return tuple(reversed(self.effective))

    @property
    def lookup_names(self) -> tuple[str, ...]:
        """Effective dependency delivered names in lookup order."""
        return tuple(entry.delivered_name for entry in self.lookup_order)

    def entry_for(self, name: str) -> DependencyEntry | None:
        """The first raw entry whose folded delivered name matches *name*."""
        folded = fold_identifier(name)
        for entry in self.entries:
            if entry.folded_name == folded:
                return entry
        return None


def _extract_logical_name(trimmed: str) -> tuple[str, str | None]:
    """Extract the library name and any known path prefix from *trimmed*."""
    separator_index = max((trimmed.rfind(separator) for separator in _PATH_SEPARATORS), default=-1)
    if separator_index >= 0:
        prefix = trimmed[: separator_index + 1]
        return trimmed[separator_index + 1 :], prefix
    if trimmed[: len(_LIBS_PREFIX)].upper() == _LIBS_PREFIX:
        return trimmed[len(_LIBS_PREFIX) :], trimmed[: len(_LIBS_PREFIX)]
    return trimmed, None


def _deliver_name(name: str) -> tuple[str, bool]:
    """Apply the native 100-byte destination limit to *name*."""
    try:
        raw = name.encode("cp1252")
        codec = "cp1252"
    except UnicodeEncodeError:
        raw = name.encode("utf-8")
        codec = "utf-8"
    if len(raw) <= MAX_DEPENDENCY_NAME_BYTES:
        return name, False
    truncated = raw[:MAX_DEPENDENCY_NAME_BYTES]
    if codec == "cp1252":
        return truncated.decode("cp1252"), True
    return truncated.decode("utf-8", errors="ignore"), True


def _name_problem(delivered_name: str) -> DependencyNameProblem | None:
    if not is_unit_name(delivered_name):
        return DependencyNameProblem.UNSAFE
    return None


def parse_dependency_text(text: str) -> DependencyDeclarations:
    """Parse dependency sidecar *text* preserving spans, facts, and duplicates."""
    entries: list[DependencyEntry] = []
    seen: set[str] = set()
    line_number = 1
    offset = 0
    for raw_with_ending in text.splitlines(keepends=True):
        raw_line = raw_with_ending
        if raw_line.endswith("\r\n"):
            raw_line = raw_line[:-2]
        elif raw_line.endswith(("\n", "\r")):
            raw_line = raw_line[:-1]
        line_offset = offset
        offset += len(raw_with_ending)
        line_number += 1
        trimmed_text = raw_line.strip()
        if not trimmed_text:
            continue
        leading = len(raw_line) - len(raw_line.lstrip())
        start = line_offset + leading
        span = SourceSpan(start=start, end=start + len(trimmed_text), line=line_number - 1, column=leading + 1)
        logical_name, path_prefix = _extract_logical_name(trimmed_text)
        effective_name = logical_name
        delivered_name, truncated = _deliver_name(effective_name)
        folded = fold_identifier(delivered_name)
        duplicate = folded in seen
        seen.add(folded)
        entries.append(
            DependencyEntry(
                text=raw_line,
                span=span,
                logical_name=logical_name,
                effective_name=effective_name,
                delivered_name=delivered_name,
                folded_name=folded,
                duplicate=duplicate,
                trimmed=trimmed_text != raw_line,
                truncated=truncated,
                path_prefix=path_prefix,
                problem=_name_problem(delivered_name),
            )
        )
    return DependencyDeclarations(tuple(entries))
