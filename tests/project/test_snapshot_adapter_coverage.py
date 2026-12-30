"""Coverage tests for snapshot_adapter.py defensive and branch paths.

These tests cover lines and branches not exercised by
``test_snapshot_adapter.py``: helper-function fallbacks, fail-closed raise
paths, modifier collection, and defensive skip branches.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import DataType, SourceSpan, Variable
from sattline_parser.project import (
    LoadMode,
    LoadValidation,
    SattLineProject,
    StaleProjectError,
)
from sattline_parser.project.introspection import ResolvedDefinition, ResolvedReference
from sattline_parser.project.models import SattLineProgram
from sattline_parser.project.resolution import DefinitionNamespace
from sattline_parser.project.snapshot_adapter import (
    SnapshotAdapter,
    _fallback_reasons_for,
    _kind_for,
    _path_segment_for,
    _variable_modifiers,
    _walk_declaration_paths,
)
from sattline_parser.project.snapshot_keys import TypeOwnerState
from sattline_parser.revisions import (
    DatecodeConflictState,
    DatecodePresence,
    DeclarationKind,
    DeclarationRevision,
    DeclarationRevisionInventory,
    RevisionFallbackReason,
    UnitKind,
)

from ._support import write_file

_HEADER = (
    '"Syntax version 2.23"\n'
    '"Original file date: ---"\n'
    '"Program date: ---, name: {name}"\n'
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
)

_FOOTER = "ENDDEF (*BasePicture*);\n"


def _source(name: str, body: str = "") -> str:
    return _HEADER.format(name=name) + body + _FOOTER


def _load(root: Path, targets: tuple[str, ...] = ("Main",)) -> SattLineProject:
    return SattLineProject.load(
        [root],
        mode=LoadMode.DRAFT,
        targets=targets,
        validate=LoadValidation.NONE,
    )


def _record_body() -> str:
    return "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*Rec*);\n"


# ---------------------------------------------------------------------------
# _path_segment_for / _kind_for fallbacks (defensive, unreachable via parse)
# ---------------------------------------------------------------------------


def test_path_segment_for_unknown_node_returns_empty() -> None:
    """Line 103: _path_segment_for returns "" for unrecognised node types."""
    assert _path_segment_for(object()) == ""


def test_kind_for_unknown_node_returns_none() -> None:
    """Line 120: _kind_for returns None for unrecognised node types."""
    assert _kind_for(object()) is None


def test_walk_declaration_paths_skips_unknown_nodes() -> None:
    """Line 152: _walk_declaration_paths returns early when kind is None."""
    results = list(_walk_declaration_paths(object(), (), (), {}))
    assert results == []


# ---------------------------------------------------------------------------
# SingleModule and FrameModule declaration walking (lines 100, 115, 117)
# ---------------------------------------------------------------------------


def test_exported_definitions_walks_single_and_frame_modules(tmp_path: Path) -> None:
    """Lines 100, 115, 117: SingleModule and FrameModule submodules are walked.

    _walk_declaration_paths visits every declaration node. SingleModule and
    FrameModule submodules exercise the module/frame-module kind and path
    segment branches even though they are not exported definitions.
    """
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            _record_body() + "SUBMODULES\n"
            "   Sub1 Invocation : MODULEDEFINITION DateCode_ 2\n"
            "   ENDDEF (*Sub1*);\n"
            "   Frame1 Invocation : MODULEDEFINITION DateCode_ 3 (Frame_Module)\n"
            "   ENDDEF (*Frame1*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    # exported_definitions walks all declaration paths internally.
    exported = adapter.exported_definitions("Main")

    # Only the record is exported; the modules are walked but not exported.
    assert len(exported) == 1


# ---------------------------------------------------------------------------
# _fallback_reasons_for branch coverage (lines 169, 171, 173, 175)
# ---------------------------------------------------------------------------


def _real_revision(tmp_path: Path) -> DeclarationRevision:
    """Load a project and return a real DeclarationRevision for the record."""
    root = tmp_path / "libs"
    write_file(root, "Main.s", _source("Main", _record_body()))
    project = _load(root)
    adapter = SnapshotAdapter(project)
    inventory = adapter.revision_inventory("Main")
    return next(r for r in inventory.revisions if r.name == "Rec")


def test_fallback_reasons_datecode_not_applicable(tmp_path: Path) -> None:
    """Line 169: DatecodePresence.NOT_APPLICABLE yields DATECODE_NOT_APPLICABLE."""
    revision = _real_revision(tmp_path)
    modified = replace(revision, datecode_presence=DatecodePresence.NOT_APPLICABLE)

    reasons = _fallback_reasons_for(modified)

    assert RevisionFallbackReason.DATECODE_NOT_APPLICABLE in reasons


def test_fallback_reasons_datecode_conflict(tmp_path: Path) -> None:
    """Line 171: DatecodeConflictState.CONFLICT yields CONFLICT."""
    revision = _real_revision(tmp_path)
    modified = replace(revision, datecode_conflict=DatecodeConflictState.CONFLICT)

    reasons = _fallback_reasons_for(modified)

    assert RevisionFallbackReason.CONFLICT in reasons


def test_fallback_reasons_duplicate(tmp_path: Path) -> None:
    """Line 173: duplicate=True yields DUPLICATE."""
    revision = _real_revision(tmp_path)
    modified = replace(revision, duplicate=True)

    reasons = _fallback_reasons_for(modified)

    assert RevisionFallbackReason.DUPLICATE in reasons


def test_fallback_reasons_incomplete_source_range(tmp_path: Path) -> None:
    """Line 175: range_complete=False yields INCOMPLETE_SOURCE_RANGE."""
    revision = _real_revision(tmp_path)
    modified = replace(revision, range_complete=False)

    reasons = _fallback_reasons_for(modified)

    assert RevisionFallbackReason.INCOMPLETE_SOURCE_RANGE in reasons


def test_fallback_reasons_all_combined(tmp_path: Path) -> None:
    """All fallback reason branches fire together on a fully degraded revision."""
    revision = _real_revision(tmp_path)
    modified = replace(
        revision,
        datecode_presence=DatecodePresence.NOT_APPLICABLE,
        datecode_conflict=DatecodeConflictState.CONFLICT,
        duplicate=True,
        range_complete=False,
    )

    reasons = _fallback_reasons_for(modified)

    assert RevisionFallbackReason.DATECODE_NOT_APPLICABLE in reasons
    assert RevisionFallbackReason.CONFLICT in reasons
    assert RevisionFallbackReason.DUPLICATE in reasons
    assert RevisionFallbackReason.INCOMPLETE_SOURCE_RANGE in reasons


# ---------------------------------------------------------------------------
# _variable_modifiers branch coverage (lines 195, 197-198, 206)
# ---------------------------------------------------------------------------


def test_variable_modifiers_global_flag() -> None:
    """Line 195: global_var=True appends 'global'."""
    variable = Variable(name="G", datatype="integer", global_var=True)

    assert _variable_modifiers(variable) == ("global",)


def test_variable_modifiers_attribute_order() -> None:
    """Lines 197-198: attribute_order entries are appended in order, deduplicated."""
    variable = Variable(
        name="A",
        datatype="integer",
        attribute_order=("const", "state", "const"),
    )

    result = _variable_modifiers(variable)

    assert result == ("const", "state")


def test_variable_modifiers_boolean_flags() -> None:
    """Line 206: const/state/opsave/secure flags append their names."""
    variable = Variable(
        name="F",
        datatype="integer",
        const=True,
        state=True,
        opsave=True,
        secure=True,
    )

    result = _variable_modifiers(variable)

    assert "const" in result
    assert "state" in result
    assert "opsave" in result
    assert "secure" in result


def test_variable_modifiers_combined_dedup() -> None:
    """Lines 195-206: combined sources deduplicate across all append paths."""
    variable = Variable(
        name="C",
        datatype="integer",
        global_var=True,
        const=True,
        attribute_order=("const", "global"),
    )

    result = _variable_modifiers(variable)

    # 'global' from global_var, then 'const' from attribute_order.
    # The flag loop sees const already present and skips it.
    assert result == ("global", "const")


def test_variable_modifiers_empty() -> None:
    """No modifiers yields an empty tuple."""
    variable = Variable(name="E", datatype="integer")

    assert _variable_modifiers(variable) == ()


# ---------------------------------------------------------------------------
# _view_key_for KeyError (line 247)
# ---------------------------------------------------------------------------


def test_view_key_for_unregistered_program_raises(tmp_path: Path) -> None:
    """Line 247: _view_key_for raises KeyError for a program not in the project."""
    root = tmp_path / "libs"
    write_file(root, "Main.s", _source("Main", _record_body()))
    project = _load(root)
    adapter = SnapshotAdapter(project)

    outsider = SattLineProgram(
        name="Outsider",
        code=parse_source_text(_source("Outsider")),
    )

    with pytest.raises(KeyError, match="not loaded in this project"):
        adapter.dependency_edges_and_order(outsider)


# ---------------------------------------------------------------------------
# _find_type_owner builtin record spec (line 368)
# ---------------------------------------------------------------------------


def test_type_owner_builtin_record_spec(tmp_path: Path) -> None:
    """Line 368: a builtin record spec name (non-scalar) resolves as BUILTIN.

    'AcofType' is in BUILTIN_RECORD_SPECS but is not a ScalarDatatype, so it
    falls through the scalar check and matches the builtin record loop.
    """
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Value: AcofType;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")
    field = exported[0].definition.fields[0]

    assert field.type_owner_state is TypeOwnerState.BUILTIN
    assert field.type_owner_key is None


# ---------------------------------------------------------------------------
# dependency_edges_and_order skip missing program (line 310)
# ---------------------------------------------------------------------------


def test_dependency_edges_skip_view_key_not_in_programs(tmp_path: Path) -> None:
    """Line 310: a dependency view key absent from _programs is skipped."""
    root = tmp_path / "libs"
    write_file(root, "Lib.s", _source("Lib"))
    write_file(root, "Main.s", _source("Main"))
    write_file(root, "Main.l", "Lib\n")
    project = _load(root)
    adapter = SnapshotAdapter(project)

    # Inject a bogus view key into the cached lookup dependencies.
    # View keys are lowercase folded spellings.
    real_lookup = adapter._lookup_dependencies_for()
    corrupted = dict(real_lookup)
    corrupted["main"] = (*corrupted.get("main", ()), "ghostview")
    adapter._lookup_dependencies = corrupted

    edges, order = adapter.dependency_edges_and_order("Main")

    # The real Lib edge is present; the GhostView entry is silently skipped.
    assert len(edges) == 1
    assert edges[0].target_unit_key == "LIB"
    assert order == ("LIB",)


# ---------------------------------------------------------------------------
# _all_visible_exported_definitions skip missing program (line 588)
# ---------------------------------------------------------------------------


def test_all_visible_exported_skip_view_key_not_in_programs(tmp_path: Path) -> None:
    """Line 588: _all_visible_exported_definitions skips absent view keys."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Lib.s",
        _source("Lib", _record_body()),
    )
    write_file(root, "Main.s", _source("Main"))
    write_file(root, "Main.l", "Lib\n")
    project = _load(root)
    adapter = SnapshotAdapter(project)

    real_lookup = adapter._lookup_dependencies_for()
    corrupted = dict(real_lookup)
    corrupted["main"] = (*corrupted.get("main", ()), "ghostview")
    adapter._lookup_dependencies = corrupted

    # referenced_boundary calls _all_visible_exported_definitions internally.
    boundary = adapter.referenced_boundary("Main")

    assert len(boundary.sha256) == 64


# ---------------------------------------------------------------------------
# exported_definitions fail-closed: AST node span issues (lines 515, 521)
# ---------------------------------------------------------------------------


def test_exported_definitions_fails_closed_on_ast_node_missing_span(tmp_path: Path) -> None:
    """Line 515: an exported AST node with declaration_span=None raises."""
    root = tmp_path / "libs"
    write_file(root, "Main.s", _source("Main", _record_body()))
    project = _load(root)
    adapter = SnapshotAdapter(project)

    original_walk = _walk_declaration_paths

    def corrupted_walk(
        node: object,
        parent_path_key: tuple[str, ...],
        parent_qualified_path_key: tuple[tuple[str, int], ...],
        sibling_occurrences: dict[str, int],
    ) -> Iterator[tuple[DeclarationKind, tuple[str, ...], tuple[tuple[str, int], ...], object]]:
        for kind, path_key, qualified_path_key, child in original_walk(
            node,
            parent_path_key,
            parent_qualified_path_key,
            sibling_occurrences,
        ):
            if isinstance(child, DataType):
                yield kind, path_key, qualified_path_key, replace(child, declaration_span=None)
            else:
                yield kind, path_key, qualified_path_key, child

    with (
        patch(
            "sattline_parser.project.snapshot_adapter._walk_declaration_paths",
            side_effect=corrupted_walk,
        ),
        pytest.raises(StaleProjectError, match="no declaration span"),
    ):
        adapter.exported_definitions("Main")


def test_exported_definitions_fails_closed_on_duplicate_ast_node_spans(tmp_path: Path) -> None:
    """Line 521: two exported AST nodes sharing a span start raise."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n"
            "   RecA = RECORD DateCode_ 2\n"
            "      Value: integer;\n"
            "   ENDDEF (*RecA*);\n"
            "   RecB = RECORD DateCode_ 3\n"
            "      Value: integer;\n"
            "   ENDDEF (*RecB*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    original_walk = _walk_declaration_paths
    captured_starts: list[int] = []

    def corrupted_walk(
        node: object,
        parent_path_key: tuple[str, ...],
        parent_qualified_path_key: tuple[tuple[str, int], ...],
        sibling_occurrences: dict[str, int],
    ) -> Iterator[tuple[DeclarationKind, tuple[str, ...], tuple[tuple[str, int], ...], object]]:
        for kind, path_key, qualified_path_key, child in original_walk(
            node,
            parent_path_key,
            parent_qualified_path_key,
            sibling_occurrences,
        ):
            if isinstance(child, DataType) and child.declaration_span is not None:
                span = child.declaration_span
                captured_starts.append(span.start)
                if len(captured_starts) >= 2:
                    # Force the second node to share the first node's span start.
                    child = replace(
                        child,
                        declaration_span=SourceSpan(
                            start=captured_starts[0],
                            end=span.end,
                            line=span.line,
                            column=span.column,
                        ),
                    )
            yield kind, path_key, qualified_path_key, child

    with (
        patch(
            "sattline_parser.project.snapshot_adapter._walk_declaration_paths",
            side_effect=corrupted_walk,
        ),
        pytest.raises(StaleProjectError, match="duplicate AST node span start"),
    ):
        adapter.exported_definitions("Main")


# ---------------------------------------------------------------------------
# exported_definitions fail-closed: index/AST join mismatches (lines 547, 560)
# ---------------------------------------------------------------------------


def test_exported_definitions_fails_closed_on_missing_ast_node(tmp_path: Path) -> None:
    """Line 547: an index definition whose span matches no AST node raises."""
    root = tmp_path / "libs"
    write_file(root, "Main.s", _source("Main", _record_body()))
    project = _load(root)
    adapter = SnapshotAdapter(project)
    index = project.index

    original_definitions_for = index.definitions_for

    def corrupted_definitions_for(unit: str | None = None) -> tuple[ResolvedDefinition, ...]:
        definitions = list(original_definitions_for(unit))
        for i, definition in enumerate(definitions):
            if definition.namespace in (DefinitionNamespace.DATATYPE, DefinitionNamespace.MODULETYPE):
                wrong_span = SourceSpan(start=888888, end=889999, line=8888, column=1)
                definitions[i] = replace(definition, span=wrong_span)
                break
        return tuple(definitions)

    # The wrong span also will not match a revision fact, so patch
    # revision_inventory to add a matching revision at the wrong span.
    original_inventory = adapter.revision_inventory

    def corrupted_inventory(
        unit: str | SattLineProgram,
        *,
        unit_kind: UnitKind = UnitKind.UNKNOWN,
    ) -> DeclarationRevisionInventory:
        inventory = original_inventory(unit, unit_kind=unit_kind)
        revisions = list(inventory.revisions)
        for i, revision in enumerate(revisions):
            if revision.name == "Rec":
                revisions[i] = replace(
                    revision,
                    full_range=SourceSpan(start=888888, end=889999, line=8888, column=1),
                )
                break
        return replace(inventory, revisions=tuple(revisions))

    with (
        patch.object(index, "definitions_for", side_effect=corrupted_definitions_for),
        patch.object(adapter, "revision_inventory", side_effect=corrupted_inventory),
        pytest.raises(StaleProjectError, match="no matching AST node"),
    ):
        adapter.exported_definitions("Main")


def test_exported_definitions_fails_closed_on_unclaimed_revision(tmp_path: Path) -> None:
    """Line 560: a revision fact not claimed by any index definition raises."""
    root = tmp_path / "libs"
    write_file(root, "Main.s", _source("Main", _record_body()))
    project = _load(root)
    adapter = SnapshotAdapter(project)
    index = project.index

    original_definitions_for = index.definitions_for

    def empty_definitions_for(unit: str | None = None) -> tuple[ResolvedDefinition, ...]:
        # Return only non-exported definitions, leaving the record revision
        # unclaimed by any index definition.
        definitions = original_definitions_for(unit)
        return tuple(
            d for d in definitions if d.namespace not in (DefinitionNamespace.DATATYPE, DefinitionNamespace.MODULETYPE)
        )

    with (
        patch.object(index, "definitions_for", side_effect=empty_definitions_for),
        pytest.raises(StaleProjectError, match="no matching index definition"),
    ):
        adapter.exported_definitions("Main")


# ---------------------------------------------------------------------------
# referenced_boundary: target key resolves to no index definition (632-633)
# ---------------------------------------------------------------------------


def test_referenced_boundary_target_key_not_in_index(tmp_path: Path) -> None:
    """Lines 632-633: a reference target_key with no index definition is kept
    explicitly missing rather than silently dropped."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n"
            "   TypeA = MODULEDEFINITION DateCode_ 3\n"
            "   ENDDEF (*TypeA*);\n"
            "SUBMODULES\n"
            "   Inst Invocation : TypeA;\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)
    index = project.index

    original_references_for = index.references_for

    def corrupted_references_for(unit: str | None = None) -> tuple[ResolvedReference, ...]:
        refs = list(original_references_for(unit))
        if refs:
            # Give the first reference a target_key that resolves to no
            # index definition.
            refs[0] = replace(refs[0], target_key="BOGUS|nonexistent|key")
        return tuple(refs)

    with (
        patch.object(index, "references_for", side_effect=corrupted_references_for),
        patch.object(index, "definition", return_value=None),
    ):
        boundary = adapter.referenced_boundary("Main")

    # The dangling target key is reported as missing (fails closed).
    assert "BOGUS|nonexistent|key" in boundary.missing_definition_keys
