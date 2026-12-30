"""Tests for the ProjectIndex resolved-access attach seam and derivation state.

Covers the attach seam before and after project-wide finalization, the
genuine-derivation counter, the materialized per-unit state accessor, the
canonical-to-internal unit key mapping including collision-suffixed
shared-casefold groups, and the graphics origin delegation to the shared
ownership helper.
"""

from __future__ import annotations

from pathlib import Path
from types import MappingProxyType

import pytest

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.project import (
    AccessMode,
    AccessRole,
    LoadMode,
    ProgramFormat,
    ProjectIndex,
    ResolvedAccess,
    SattLineProgram,
    SymbolKind,
)
from sattline_parser.project.ownership import (
    graphics_origin,
    program_library_name,
    program_source_key,
)

from .test_index_composition import _multi_unit_project, _source


def _access(
    owner: str,
    text: str,
    *,
    source: str = "Main",
    line: int = 1,
    column: int = 1,
    start: int = 0,
    end: int = 1,
) -> ResolvedAccess:
    """One synthetic access row owned by *owner*."""
    return ResolvedAccess(
        owner=owner,
        program="Main",
        source=source,
        file=source,
        library=None,
        module_path=("Main",),
        kind=SymbolKind.VARIABLE,
        text=text,
        state=None,
        role=AccessRole.READ,
        mode=AccessMode.READ,
        line=line,
        column=column,
        length=end - start,
        span=SourceSpan(start=start, end=end, line=line, column=column),
        target_key=None,
        unresolved_reason=None,
    )


def _injected_main_rows() -> tuple[ResolvedAccess, ...]:
    """Synthetic rows that no genuine derivation of the fixture project produces."""
    return (
        _access("MAIN", "Injected", source="Main", line=91, column=3, start=900, end=908),
        _access("MAIN", "InjectedAgain", source="Main", line=92, column=3, start=910, end=923),
    )


def _collision_index() -> ProjectIndex:
    """An index whose two units share one folded name, forcing a suffixed key."""
    first = SattLineProgram(name="Dup", code=parse_source_text(_source("Dup"), log_failures=False))
    second = SattLineProgram(name="DUP", code=parse_source_text(_source("DUP"), log_failures=False))
    return ProjectIndex({"alpha": first, "beta": second})


def test_attach_before_and_after_finalization_yield_identical_unions() -> None:
    """Project-wide queries return the same deduped union either way."""
    injected = _injected_main_rows()

    before = _multi_unit_project().index
    assert before.attach_unit_accesses("MAIN", injected)
    union_before = before.accesses

    after = _multi_unit_project().index
    derived_union = after.accesses
    assert after.attach_unit_accesses("MAIN", injected)
    union_after = after.accesses

    assert union_before == union_after
    assert union_before != derived_union
    assert all(access.owner != "MAIN" or access in injected for access in union_before)
    assert {access.text for access in union_before if access.owner == "MAIN"} == {
        "Injected",
        "InjectedAgain",
    }
    assert before.access_derivations == 2
    assert after.access_derivations == 3


def test_attach_after_finalization_invalidates_the_built_union() -> None:
    """Attaching after the union was built resets it so aggregates rebuild."""
    index = _multi_unit_project().index
    derived_main = index.accesses_for("Main")
    derived_union = index.accesses
    assert index._accesses_built is True

    injected = _injected_main_rows()
    assert index.attach_unit_accesses("MAIN", injected)
    assert index._accesses_built is False
    assert index._accesses == ()

    union = index.accesses
    assert index.access_derivations == 3
    assert index.accesses_for("Main") == injected
    assert union != derived_union
    assert not any(access in derived_main for access in union if access.owner == "MAIN")
    assert {access.text for access in union if access.owner == "MAIN"} == {"Injected", "InjectedAgain"}


def test_attach_rejects_foreign_owner_without_mutation() -> None:
    """A foreign owner or unknown unit key returns False and changes nothing."""
    index = _multi_unit_project().index
    foreign = _access("LIB", "Foreign", source="Lib")
    mixed = (_access("MAIN", "Mine"), foreign)

    assert index.attach_unit_accesses("MAIN", mixed) is False
    assert index.attach_unit_accesses("MAIN", (foreign,)) is False
    assert index.attach_unit_accesses("NOPE", (_access("NOPE", "Ghost"),)) is False

    assert index._unit_accesses == {}
    assert index._unit_access_location_indexes == {}
    assert index._accesses_built is False
    assert index.access_derivations == 0
    assert dict(index.materialized_unit_accesses) == {}

    built_union = index.accesses
    assert index.attach_unit_accesses("MAIN", (foreign,)) is False
    assert index._accesses_built is True
    assert index._accesses == built_union
    assert index.access_derivations == 3


def test_attach_invalidates_the_unit_location_index() -> None:
    """Location queries after attach reflect the attached rows, not stale ones."""
    index = _multi_unit_project().index
    derived = index.accesses_for("Main")
    span_row = next(access for access in derived if access.span is not None)
    assert span_row.span is not None
    source = span_row.source
    line = span_row.span.line

    stale = index.accesses_at(source, line, None, unit="Main")
    assert stale
    assert index.accesses_at(source, 91, None, unit="Main") == ()

    injected = _injected_main_rows()
    assert index.attach_unit_accesses("MAIN", injected)

    assert index.accesses_at(source, 91, None, unit="Main") == (injected[0],)
    assert index.accesses_at(source, 92, None, unit="Main") == (injected[1],)
    assert index.accesses_at(source, line, None, unit="Main") == ()
    assert index.accesses_at(source, 91, None) == (injected[0],)


def test_attach_empty_tuple_suppresses_derivation() -> None:
    """An attached empty tuple is materialized state, not a derivation miss."""
    index = _multi_unit_project().index

    assert index.attach_unit_accesses("MAIN", ())
    assert index.access_derivations == 0
    assert index.accesses_for("Main") == ()
    assert index.access_derivations == 0
    assert dict(index.materialized_unit_accesses) == {"MAIN": ()}

    union = index.accesses
    assert index.access_derivations == 2
    assert all(access.owner != "MAIN" for access in union)


def test_access_derivations_counts_genuine_derivations_only() -> None:
    """The counter increments on derivation, never on attach or cache hits."""
    index = _multi_unit_project().index
    assert index.access_derivations == 0

    injected = _injected_main_rows()
    assert index.attach_unit_accesses("MAIN", injected)
    assert index.access_derivations == 0

    assert index.accesses_for("Main") == injected
    assert index.accesses_for("Main") == injected
    assert index.access_derivations == 0

    index.accesses_for("Lib")
    assert index.access_derivations == 1
    index.accesses_for("Lib")
    assert index.access_derivations == 1

    first_union = index.accesses
    assert index.access_derivations == 2
    assert index.accesses == first_union
    assert index.access_derivations == 2

    replacement = (_access("LIB", "Replacement", source="Lib"),)
    assert index.attach_unit_accesses("LIB", replacement)
    assert index.access_derivations == 2
    assert index.accesses_for("Lib") == replacement
    assert index.access_derivations == 2

    assert dict(index.materialized_unit_accesses)
    assert index.internal_unit_key("MAIN") == "MAIN"
    assert index.access_derivations == 2


def test_materialized_unit_accesses_reflects_derived_and_attached_state() -> None:
    """The accessor exposes current per-unit state as an immutable fresh copy."""
    index = _multi_unit_project().index

    empty = index.materialized_unit_accesses
    assert isinstance(empty, MappingProxyType)
    assert dict(empty) == {}
    assert index._unit_accesses == {}
    assert index._contexts == {}
    assert index.access_derivations == 0

    snapshot = index.materialized_unit_accesses
    index._unit_accesses["OTHER"] = ()
    assert "OTHER" not in snapshot
    del index._unit_accesses["OTHER"]

    injected = _injected_main_rows()
    assert index.attach_unit_accesses("MAIN", injected)
    attached_state = index.materialized_unit_accesses
    assert dict(attached_state) == {"MAIN": injected}

    index.accesses_for("Lib")
    grown = index.materialized_unit_accesses
    assert set(grown) == {"LIB", "MAIN"}
    assert set(attached_state) == {"MAIN"}
    assert grown is not attached_state

    assert index.accesses
    complete = index.materialized_unit_accesses
    assert set(complete) == set(index._ordered_unit_keys)
    assert set(grown) == {"LIB", "MAIN"}


def test_internal_unit_key_maps_canonical_keys_exactly() -> None:
    """Every unambiguous canonical key maps to its internal unit key."""
    index = _multi_unit_project().index

    for unit_key, program in index.programs_by_unit().items():
        assert index.internal_unit_key(program.identity.key) == unit_key
    assert index.internal_unit_key("MAIN") == "MAIN"

    assert index.internal_unit_key("NOPE") is None
    assert index.internal_unit_key("Main") is None
    assert index.internal_unit_key("") is None


def test_internal_unit_key_fails_closed_for_shared_casefold_groups() -> None:
    """A canonical key shared by collision-suffixed units is ambiguous."""
    index = _collision_index()

    assert index._ordered_unit_keys == ("DUP", "DUP\x00beta")
    canonical_keys = {program.identity.key for program in index.programs_by_unit().values()}
    assert canonical_keys == {"DUP"}

    assert index.internal_unit_key("DUP") is None
    assert index.internal_unit_key("NOPE") is None

    suffixed_row = _access("DUP\x00beta", "Injected", source="DUP")
    assert index.attach_unit_accesses("DUP\x00beta", (suffixed_row,))
    assert index.accesses_for("DUP\x00beta") == (suffixed_row,)

    plain_row = _access("DUP", "Plain", source="DUP")
    assert index.attach_unit_accesses("DUP", (suffixed_row,)) is False
    assert index.attach_unit_accesses("DUP", (plain_row,))
    assert index.accesses_for("DUP") == (plain_row,)
    assert index.access_derivations == 0


def _previous_graphics_origin(program: SattLineProgram) -> tuple[str, str, str | None] | None:
    """The index graphics origin derivation before it delegated to ownership."""
    source_path = program.source_path
    if source_path is None:
        return None
    extension = program.format.graphics_ext
    if extension is None:
        suffix = source_path.suffix.lower()
        if suffix == ".s":
            extension = ".g"
        elif suffix == ".x":
            extension = ".y"
        else:
            return None
    graphics_path = source_path.with_suffix(extension)
    file = graphics_path.name
    library = program_library_name(program)
    return program_source_key(file, library), file, library


def _graphics_program(
    suffix: str | None,
    *,
    graphics_ext: str | None = None,
    library: str | None = None,
) -> SattLineProgram:
    return SattLineProgram(
        name="Main",
        code=parse_source_text(_source("Main"), log_failures=False),
        source_path=None if suffix is None else Path(f"/tmp/Main{suffix}"),
        library=library,
        format=ProgramFormat(mode=LoadMode.OFFICIAL, graphics_ext=graphics_ext),
    )


@pytest.mark.parametrize(
    ("suffix", "graphics_ext", "library", "expected"),
    [
        (".s", None, None, ("Main.g", "Main.g", None)),
        (".x", None, None, ("Main.y", "Main.y", None)),
        (".s", None, "libs", ("libs/Main.g", "Main.g", "libs")),
        (".x", None, "libs", ("libs/Main.y", "Main.y", "libs")),
        (".s", ".g", None, ("Main.g", "Main.g", None)),
        (".x", ".y", "libs", ("libs/Main.y", "Main.y", "libs")),
        (".S", None, None, ("Main.g", "Main.g", None)),
        (".p", None, None, None),
        (None, None, None, None),
    ],
)
def test_graphics_origin_delegation_matches_the_previous_derivation(
    suffix: str | None,
    graphics_ext: str | None,
    library: str | None,
    expected: tuple[str, str, str | None] | None,
) -> None:
    """The delegated helper agrees with the previous index derivation."""
    program = _graphics_program(suffix, graphics_ext=graphics_ext, library=library)

    assert ProjectIndex._graphics_origin(program) == expected
    assert ProjectIndex._graphics_origin(program) == _previous_graphics_origin(program)
    assert ProjectIndex._graphics_origin(program) == graphics_origin(program)


def test_graphics_origin_delegation_propagates_invalid_extensions() -> None:
    """An invalid recorded extension raises from every derivation path."""
    program = _graphics_program(".s", graphics_ext="g")

    with pytest.raises(ValueError):
        ProjectIndex._graphics_origin(program)
    with pytest.raises(ValueError):
        _previous_graphics_origin(program)
    with pytest.raises(ValueError):
        graphics_origin(program)


def test_batch_attach_is_all_or_nothing() -> None:
    """One bad row or key in a multi-unit plan attaches nothing at all."""
    index = _multi_unit_project().index
    plan = {
        "MAIN": (_access("MAIN", "Mine"),),
        "LIB": (_access("MAIN", "WrongOwner"),),
    }
    assert index.attach_unit_accesses_many(plan) is False
    assert index.attach_unit_accesses_many({"NOPE": (_access("NOPE", "Ghost"),)}) is False
    assert dict(index.materialized_unit_accesses) == {}
    assert index.access_derivations == 0


def test_batch_attach_success_applies_every_unit() -> None:
    index = _multi_unit_project().index
    plan = {
        "MAIN": (_access("MAIN", "Mine"),),
        "LIB": (_access("LIB", "LibRow", source="Lib"),),
    }
    assert index.attach_unit_accesses_many(plan) is True
    assert set(index.materialized_unit_accesses) == {"MAIN", "LIB"}
    assert index.access_derivations == 0
    union = index.accesses
    assert {"MAIN", "LIB"} <= {row.owner for row in union}
    # The unattached unit is still derived lazily by the project-wide query.
    assert index.access_derivations == 1


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
