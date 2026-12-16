"""Parse+validate helpers shared by ``check``, ``diff`` and ``corpus``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TypedDict

from sattline_parser.api import parse_and_validate, split_source_lines
from sattline_parser.ast import BasePicture, FrameModule, ModuleTypeDef, SingleModule
from sattline_parser.errors import PARSE_FAILURES

from ._findings import Finding, finding_from_diagnostic, finding_from_parse_error
from ._io import encoding_name

__all__ = ["Analysis", "Summary", "SummaryCounts", "analyse", "summarise"]

_ModuleNode = BasePicture | SingleModule | FrameModule | ModuleTypeDef


class SummaryCounts(TypedDict):
    """Structural counts across the whole module tree of one unit."""

    module_types: int
    submodules: int
    local_variables: int
    sequences: int
    equationblocks: int
    graph_objects: int
    interact_objects: int


class Summary(TypedDict):
    """The structural summary of one unit emitted by ``parse`` and ``diff``."""

    file: str
    program: str | None
    name: str
    encoding: str
    counts: SummaryCounts


def _module_nodes(root: BasePicture) -> list[_ModuleNode]:
    """Every module body in the file, the root and each nested declaration.

    A module-type instance is a reference, not a body, so it contributes to the
    submodule count but is not descended into. A module-type definition is a body
    and is counted, so a template's declarations are not silently skipped.
    """
    nodes: list[_ModuleNode] = []
    stack: list[_ModuleNode] = [root]
    while stack:
        node = stack.pop()
        nodes.append(node)
        if isinstance(node, BasePicture):
            stack.extend(node.moduletype_defs)
        stack.extend(child for child in node.submodules if isinstance(child, (SingleModule, FrameModule)))
    return nodes


@dataclass(frozen=True, slots=True)
class Analysis:
    """What one source produced: its findings and, when it parsed, its summary."""

    findings: tuple[Finding, ...]
    summary: Summary | None


def analyse(name: str, text: str, *, absolute: bool, stdin: bool = False) -> Analysis:
    """Parse and validate one source; a failure is one finding, never an exception."""
    try:
        picture, diagnostics = parse_and_validate(text, log_failures=False)
    except PARSE_FAILURES as exc:
        lines = split_source_lines(text)
        return Analysis(
            findings=(
                finding_from_parse_error(
                    exc,
                    text,
                    file=name,
                    absolute_paths=absolute,
                    stdin=stdin,
                    source_lines=lines,
                ),
            ),
            summary=None,
        )
    lines = split_source_lines(text) if diagnostics else ()
    findings = tuple(
        finding_from_diagnostic(
            diagnostic,
            file=name,
            source_text=text,
            absolute_paths=absolute,
            stdin=stdin,
            source_lines=lines,
        )
        for diagnostic in diagnostics
    )
    return Analysis(findings=findings, summary=summarise(name, text, picture))


def summarise(name: str, text: str, picture: BasePicture, *, coded: bool = False) -> Summary:
    """A structural summary of one unit (used by ``parse`` and ``diff``).

    The counts cover the whole module tree: nested submodules and module-type
    bodies contribute their declarations, sequences, equation blocks, and
    objects, so the summary agrees with a walk over the picture. ``encoding``
    names the on-disk flavor: a byte-coded stream is ``coded``, marker-compressed
    text is ``compressed``, and everything else is ``plain``.
    """
    module_nodes = _module_nodes(picture)
    return {
        "file": name,
        "program": picture.program_name,
        "name": picture.name,
        "encoding": encoding_name(text, coded=coded),
        "counts": {
            "module_types": sum(isinstance(node, ModuleTypeDef) for node in module_nodes),
            "submodules": sum(len(node.submodules) for node in module_nodes),
            "local_variables": sum(len(node.localvariables) for node in module_nodes),
            "sequences": sum(
                len(node.modulecode.sequences or ()) for node in module_nodes if node.modulecode is not None
            ),
            "equationblocks": sum(
                len(node.modulecode.equationblocks or ()) for node in module_nodes if node.modulecode is not None
            ),
            "graph_objects": sum(
                len(node.moduledef.graph_objects or ()) for node in module_nodes if node.moduledef is not None
            ),
            "interact_objects": sum(
                len(node.moduledef.interact_objects or ()) for node in module_nodes if node.moduledef is not None
            ),
        },
    }
