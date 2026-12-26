"""Tests for the public owner-aware record and field type graph."""

from __future__ import annotations

import inspect

import pytest

from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    ModuleHeader,
    ScalarDatatype,
    SourceSpan,
    Variable,
)
from sattline_parser.outcomes import OutcomeKind, OutcomeReason
from sattline_parser.semantics import (
    RecordGraph,
    RecordOwner,
    RecordOwnerKind,
    RecordShapeKind,
    variable_modifiers,
)
from sattline_parser.validation.type_graph import (
    PUBLIC_RECORD_CACHE_LIMIT,
    FieldDef,
    RecordDef,
    RecordType,
    TypeGraph,
    canonical_record_graph_core,
    field_modifiers,
    record_graph_from_core,
)


def _var(
    name: str,
    datatype: ScalarDatatype | str,
    *,
    state: bool | None = False,
    const: bool | None = False,
    opsave: bool | None = False,
    secure: bool | None = False,
    global_var: bool | None = False,
    attribute_order: tuple[str, ...] = (),
) -> Variable:
    return Variable(
        name=name,
        datatype=datatype,
        state=state,
        const=const,
        opsave=opsave,
        secure=secure,
        global_var=global_var,
        attribute_order=attribute_order,
    )


def _record(
    name: str,
    *fields: Variable,
    origin_file: str | None = None,
    origin_lib: str | None = None,
    span: SourceSpan | None = None,
) -> DataType:
    return DataType(
        name=name,
        description=None,
        datecode=None,
        var_list=list(fields),
        origin_file=origin_file,
        origin_lib=origin_lib,
        declaration_span=span,
    )


def _span(start: int) -> SourceSpan:
    return SourceSpan(start=start, end=start + 3, line=1, column=start + 1)


def test_public_graph_resolves_records_fields_and_modifiers() -> None:
    span = _span(4)
    count = _var("Count", "integer", state=True, opsave=True, attribute_order=("state", "opsave"))
    flag = _var("Flag", "boolean", const=True, attribute_order=("const",))
    graph = RecordGraph.from_datatypes([_record("Outer", count, flag, span=span)])

    resolution = graph.lookup_record("outer")
    assert resolution.kind is OutcomeKind.RESOLVED
    assert resolution.resolved is True
    assert resolution.ambiguous is False
    assert resolution.unproven is False
    assert resolution.reason is OutcomeReason.NONE
    assert resolution.candidates == ()
    assert resolution.owner == RecordOwner(kind=RecordOwnerKind.LOCAL)
    assert resolution.record is not None
    record = resolution.record
    assert record.name == "Outer"
    assert record.owner == RecordOwner(kind=RecordOwnerKind.LOCAL)
    assert record.shape.kind is RecordShapeKind.DECLARED
    assert record.shape.shape_known is True
    assert record.shape.declared is True
    assert record.shape.builtin is False
    assert record.shape.fieldless is False
    assert record.shape.opaque is False
    assert record.shape.untranscribed is False
    assert record.shape.fields_known is True
    assert record.field_names == ("Count", "Flag")
    assert record.span == span
    assert record.field("count") is not None
    assert record.field("Count") is not None
    assert record.field("Missing") is None

    field = record.field("count")
    assert field is not None
    assert field.datatype is ScalarDatatype.INTEGER
    assert field.datatype_text == "integer"
    assert field.modifiers == ("state", "opsave")
    assert field.modifiers == variable_modifiers(count)
    assert field.const is False
    assert field.state is True
    assert field.span == count.declaration_span

    field_resolution = graph.lookup_field("Outer", "COUNT")
    assert field_resolution.kind is OutcomeKind.RESOLVED
    assert field_resolution.resolved is True
    assert field_resolution.field is not None
    assert field_resolution.field.modifiers == ("state", "opsave")
    assert field_resolution.outcome.datatype == "integer"
    assert field_resolution.outcome.const is False
    assert field_resolution.outcome.state is True
    assert field_resolution.record == record
    assert field_resolution.owner == record.owner
    assert field_resolution.candidates == ()


def test_field_modifier_helpers_share_one_derivation() -> None:
    variable = _var(
        "Value",
        "integer",
        global_var=True,
        const=True,
        state=True,
        opsave=True,
        secure=True,
        attribute_order=("state", "opsave", "state"),
    )
    assert variable_modifiers(variable) == ("global", "state", "opsave", "const", "secure")
    field_def = FieldDef(name="Value", datatype=ScalarDatatype.INTEGER, const=True, state=True)
    assert field_def.modifiers == ("const", "state")
    assert field_modifiers(field_def) == ("const", "state")
    assert FieldDef(name="Value", datatype="integer").modifiers == ()


def test_record_graph_public_constructor_does_not_expose_internal_core() -> None:
    with pytest.raises(TypeError, match="build RecordGraph"):
        RecordGraph()


def test_canonical_core_helper_rejects_a_non_graph_slot() -> None:
    broken = RecordGraph.__new__(RecordGraph)
    object.__setattr__(broken, "_graph", None)
    with pytest.raises(TypeError, match="does not wrap a TypeGraph"):
        canonical_record_graph_core(broken)


def test_public_graph_from_basepicture_and_owner_metadata() -> None:
    picture = BasePicture(header=ModuleHeader(name="BasePicture", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)))
    picture.datatype_defs = [_record("Rec", _var("Value", "integer"))]
    graph = RecordGraph.from_basepicture(picture)
    resolution = graph.lookup_record("Rec")
    assert resolution.record is not None
    assert resolution.record.field_names == ("Value",)
    owners = graph.owners
    assert any(owner.kind is RecordOwnerKind.BUILTIN for owner in owners)
    assert any(owner.kind is RecordOwnerKind.LOCAL for owner in owners)


def test_owner_kinds_round_trip_through_explicit_and_inferred_lookups() -> None:
    tag = RecordOwner(unit="same", library="Lib", kind=RecordOwnerKind.LOCAL)
    declarations = [_record("LocalRec", _var("Value", "integer"), origin_file="same", origin_lib="Lib")]
    graph = RecordGraph.from_datatypes(
        declarations,
        owner_of=lambda datatype, local: tag if local else RecordOwner(kind=None),
    )
    assert tag in graph.owners
    local = graph.lookup_record("LocalRec", owner=tag)
    assert local.record is not None
    assert local.owner == tag
    inferred = graph.lookup_record("LocalRec", unit="same", library="Lib")
    assert inferred.record is not None
    assert inferred.owner == tag
    assert graph.lookup_record("LocalRec", library="Lib").record is not None
    assert graph.lookup_record("LocalRec", library="Absent").record is not None
    assert graph.lookup_record("LocalRec").record is not None


def test_explicit_unit_owner_drops_library_only_when_known_without_library() -> None:
    def owner_of(datatype: DataType, local: bool) -> RecordOwner:
        del datatype
        return RecordOwner(kind=RecordOwnerKind.UNIT, unit="unit-key") if local else RecordOwner(kind=None)

    graph = RecordGraph.from_datatypes([_record("Rec", _var("Value", "integer"))], owner_of=owner_of)
    exact = graph.lookup_record("Rec", owner=RecordOwner(kind=RecordOwnerKind.UNIT, unit="unit-key"))
    assert exact.kind is OutcomeKind.RESOLVED
    with_library = graph.lookup_record(
        "Rec",
        owner=RecordOwner(kind=RecordOwnerKind.UNIT, unit="unit-key", library="SomeLib"),
    )
    assert with_library.kind is OutcomeKind.RESOLVED
    assert with_library.record is not None
    assert with_library.owner == RecordOwner(kind=RecordOwnerKind.UNIT, unit="unit-key")
    missing = graph.lookup_record("Rec", owner=RecordOwner(kind=RecordOwnerKind.UNIT, unit="other"))
    assert missing.kind is OutcomeKind.UNRESOLVED
    assert missing.reason is OutcomeReason.UNKNOWN_DATATYPE


def test_builtin_owner_and_unknown_explicit_owner_branches() -> None:
    graph = RecordGraph.from_datatypes([_record("Rec", _var("Value", "integer"))])
    builtin = graph.lookup_record("BooleanSignal", owner=RecordOwner(kind=RecordOwnerKind.BUILTIN, unit="ignored"))
    assert builtin.record is not None
    assert builtin.record.shape.kind is RecordShapeKind.BUILTIN
    empty_owner = graph.lookup_record("Rec", owner=RecordOwner())
    assert empty_owner.record is not None
    unknown = graph.lookup_record("Rec", owner=RecordOwner(kind=RecordOwnerKind.DEPENDENCY, unit="Missing"))
    assert unknown.kind is OutcomeKind.UNRESOLVED
    unknown_with_library = graph.lookup_record(
        "Rec",
        owner=RecordOwner(kind=RecordOwnerKind.UNIT, unit="Absent", library="Lib"),
    )
    assert unknown_with_library.kind is OutcomeKind.UNRESOLVED
    with pytest.raises(ValueError, match="either an owner"):
        graph.lookup_record("Rec", owner=RecordOwner(kind=RecordOwnerKind.LOCAL), unit="Main")


def test_folded_unit_library_fallback_and_manual_duplicate_branch() -> None:
    def owner_of(datatype: DataType, local: bool) -> RecordOwner:
        del datatype
        return RecordOwner(kind=RecordOwnerKind.UNIT, unit="UnitKey") if local else RecordOwner(kind=None)

    graph = RecordGraph.from_datatypes([_record("Rec", _var("Value", "integer"))], owner_of=owner_of)
    folded = graph.lookup_record(
        "Rec",
        owner=RecordOwner(kind=RecordOwnerKind.UNIT, unit="unitkey", library="SomeLib"),
    )
    assert folded.kind is OutcomeKind.RESOLVED
    assert folded.owner == RecordOwner(kind=RecordOwnerKind.UNIT, unit="UnitKey")

    manual = record_graph_from_core(
        TypeGraph(
            {"MANUAL": RecordDef(name="Manual", fields_by_key={})},
            frozenset({"MANUAL"}),
        )
    )
    missing = manual.lookup_record("Manual")
    assert missing.kind is OutcomeKind.UNRESOLVED


def test_resolver_owner_synthesis_and_lookup_branches() -> None:
    core = TypeGraph.from_datatypes(
        (),
        record_resolver=lambda type_name, owner: None,
    )
    graph = record_graph_from_core(core)
    missing = graph.lookup_record("Rec", unit="unknown-unit")
    assert missing.kind is OutcomeKind.UNRESOLVED
    assert missing.owner == RecordOwner(unit="unknown-unit", kind=RecordOwnerKind.UNIT)
    resolver_called: list[tuple[str, tuple[str | None, str | None, str | None]]] = []

    def resolver(type_name: str, owner: tuple[str | None, str | None, str | None]) -> None:
        resolver_called.append((type_name, owner))
        return None

    with_resolver = record_graph_from_core(TypeGraph.from_datatypes((), record_resolver=resolver))
    unresolved = with_resolver.lookup_record("Rec", unit="Main")
    assert unresolved.reason is OutcomeReason.UNKNOWN_DATATYPE
    assert resolver_called
    assert graph.lookup_field("Rec", "Value", owner=RecordOwner(unit="unknown-unit")).kind is OutcomeKind.UNPROVEN


def test_local_declaration_wins_over_dependency_and_builtin() -> None:
    local = _record("BooleanSignal", _var("Local", "integer"), origin_file="Local.s", origin_lib="Local")
    dependency = _record("BooleanSignal", _var("Dependency", "real"), origin_file="Dep.s", origin_lib="Dep")
    graph = RecordGraph.from_datatypes([local], fallback=[dependency])

    local_lookup = graph.lookup_record("BooleanSignal", owner=RecordOwner(unit="Local.s", library="Local"))
    assert local_lookup.kind is OutcomeKind.RESOLVED
    assert local_lookup.record is not None
    assert local_lookup.record.field_names == ("Local",)
    assert local_lookup.record.shape.kind is RecordShapeKind.DECLARED

    dep_lookup = graph.lookup_record(
        "BooleanSignal",
        owner=RecordOwner(unit="Dep.s", library="Dep", kind=RecordOwnerKind.DEPENDENCY),
    )
    assert dep_lookup.kind is OutcomeKind.RESOLVED
    assert dep_lookup.record is not None
    assert dep_lookup.record.field_names == ("Dependency",)

    builtin_lookup = graph.lookup_record(
        "BooleanSignal",
        owner=RecordOwner(kind=RecordOwnerKind.BUILTIN),
    )
    assert builtin_lookup.record is not None
    assert builtin_lookup.record.shape.kind is RecordShapeKind.BUILTIN
    assert "Value" in builtin_lookup.record.field_names


def test_selected_dependency_is_inherited_with_origin_and_fields_inherit() -> None:
    dependency = _record(
        "Loaded",
        _var("Value", "integer", state=True),
        origin_file="Lib.s",
        origin_lib="Lib",
    )
    graph = RecordGraph.from_datatypes([], fallback=[dependency])

    resolution = graph.lookup_record("Loaded")
    assert resolution.kind is OutcomeKind.INHERITED
    assert resolution.outcome.reason is OutcomeReason.NONE
    assert resolution.outcome.inherited_from is not None
    origin = resolution.outcome.inherited_from
    assert origin.owner == "Lib.s"
    assert origin.unit == "Lib.s"
    assert origin.library == "Lib"
    assert origin.target == "Loaded"
    assert resolution.outcome.provenance == (origin,)
    assert resolution.record is not None

    inherited_field = graph.lookup_field("Loaded", "Value")
    assert inherited_field.kind is OutcomeKind.INHERITED
    assert inherited_field.outcome.inherited_from == origin
    assert inherited_field.outcome.provenance == (origin,)
    assert inherited_field.field is not None
    assert inherited_field.field.state is True
    assert inherited_field.record is not None

    explicit = graph.lookup_record(
        "Loaded",
        owner=RecordOwner(kind=RecordOwnerKind.DEPENDENCY, unit="Lib.s", library="Lib"),
    )
    assert explicit.kind is OutcomeKind.RESOLVED


def test_duplicate_local_records_are_ambiguous_with_explicit_candidates() -> None:
    first = _record("Dup", _var("Left", "integer"), span=_span(10))
    second = _record("Dup", _var("Right", "boolean"), span=_span(50))
    graph = RecordGraph.from_datatypes([first, second])

    resolution = graph.lookup_record("Dup")
    assert resolution.kind is OutcomeKind.AMBIGUOUS
    assert resolution.ambiguous is True
    assert resolution.record is None
    assert resolution.reason is OutcomeReason.AMBIGUOUS_CANDIDATES
    assert len(resolution.candidates) == 2
    assert {candidate.span for candidate in resolution.candidates} == {_span(10), _span(50)}
    assert all(candidate.target == "Dup" for candidate in resolution.candidates)
    assert all(candidate.path == ("Dup",) for candidate in resolution.candidates)

    field_resolution = graph.lookup_field("Dup", "Left")
    assert field_resolution.kind is OutcomeKind.AMBIGUOUS
    assert field_resolution.ambiguous is True
    assert field_resolution.field is None
    assert len(field_resolution.candidates) == 2
    assert field_resolution.outcome.path == ("Dup", "Left")
    assert field_resolution.outcome.field == "Left"


def test_fallback_duplicates_are_not_local_ambiguity() -> None:
    first = _record("Shared", _var("A", "integer"), origin_file="A.s", origin_lib="A")
    second = _record("Shared", _var("B", "real"), origin_file="B.s", origin_lib="B")
    graph = RecordGraph.from_datatypes([], fallback=[first, second])
    resolved = graph.lookup_record("Shared")
    assert resolved.kind is OutcomeKind.INHERITED
    assert resolved.record is not None


def test_shape_kinds_distinguish_fieldless_opaque_untranscribed_and_builtin() -> None:
    graph = RecordGraph.from_datatypes([_record("Empty", _var("Value", "integer"))])

    array_resolution = graph.lookup_record("ArrayObject")
    assert array_resolution.record is not None
    array = array_resolution.record
    assert array.shape.kind is RecordShapeKind.FIELDLESS
    assert array.shape.fieldless is True
    assert array.shape.shape_known is True
    assert array.fields == ()
    array_field = graph.lookup_field("ArrayObject", "Any")
    assert array_field.kind is OutcomeKind.UNRESOLVED
    assert array_field.reason is OutcomeReason.UNKNOWN_FIELD

    for opaque_name in ("tObject", "QueueObject"):
        opaque = graph.lookup_record(opaque_name)
        assert opaque.record is not None
        assert opaque.record.shape.kind is RecordShapeKind.OPAQUE
        assert opaque.record.shape.opaque is True
        assert opaque.record.shape.shape_known is False
        field = graph.lookup_field(opaque_name, "Anything")
        assert field.kind is OutcomeKind.UNPROVEN
        assert field.unproven is True
        assert field.reason is OutcomeReason.UNPROVEN_SHAPE
        assert field.field is None

    for untranscribed_name in ("ByteRecord", "ComliMessage", "PidType"):
        untranscribed = graph.lookup_record(untranscribed_name)
        assert untranscribed.record is not None
        assert untranscribed.record.shape.kind is RecordShapeKind.UNTRANSCRIBED
        assert untranscribed.record.shape.untranscribed is True
        assert untranscribed.record.shape.shape_known is False
        field = graph.lookup_field(untranscribed_name, "Anything")
        assert field.kind is OutcomeKind.UNPROVEN
        assert field.reason is OutcomeReason.UNMODELED_RECORD

    declared = graph.lookup_record("Empty")
    assert declared.record is not None
    assert declared.record.shape.kind is RecordShapeKind.DECLARED
    assert declared.record.shape.shape_known is True

    builtin = graph.lookup_record("StepStatus")
    assert builtin.record is not None
    assert builtin.record.shape.kind is RecordShapeKind.BUILTIN
    assert builtin.record.shape.builtin is True
    assert builtin.record.shape.shape_known is True


def test_missing_record_and_missing_field_reasons_stay_distinct() -> None:
    graph = RecordGraph.from_datatypes([_record("Known", _var("Value", "integer"))])
    missing = graph.lookup_record("Missing")
    assert missing.kind is OutcomeKind.UNRESOLVED
    assert missing.reason is OutcomeReason.UNKNOWN_DATATYPE
    assert missing.record is None

    missing_field = graph.lookup_field("Missing", "Value")
    assert missing_field.kind is OutcomeKind.UNPROVEN
    assert missing_field.reason is OutcomeReason.UNKNOWN_DATATYPE
    assert missing_field.field is None
    assert missing_field.outcome.path == ("Missing", "Value")

    known_missing = graph.lookup_field("Known", "Absent")
    assert known_missing.kind is OutcomeKind.UNRESOLVED
    assert known_missing.reason is OutcomeReason.UNKNOWN_FIELD
    assert known_missing.field is None
    assert known_missing.outcome.path == ("Known", "Absent")


def test_nested_lookup_switches_owner_and_avoids_library_cross_talk() -> None:
    outer = _record("Outer", _var("Child", "Inner"), origin_file="LibA.s", origin_lib="LibA")
    inner_a = _record("Inner", _var("Value", "integer"), origin_file="LibA.s", origin_lib="LibA")
    inner_b = _record("Inner", _var("Other", "boolean"), origin_file="LibB.s", origin_lib="LibB")
    graph = RecordGraph.from_datatypes([outer, inner_a], fallback=[inner_b])

    owner_a = RecordOwner(unit="LibA.s", library="LibA")
    owner_b = RecordOwner(unit="LibB.s", library="LibB", kind=RecordOwnerKind.DEPENDENCY)
    assert graph.lookup_record("Inner", owner=owner_a).record is not None
    local_inner = graph.lookup_record("Inner", owner=owner_a).record
    dependency_inner = graph.lookup_record("Inner", owner=owner_b).record
    assert local_inner is not None and local_inner.field_names == ("Value",)
    assert dependency_inner is not None and dependency_inner.field_names == ("Other",)

    good_path = graph.lookup_field_path("Outer", ["Child", "Value"], owner=owner_a)
    assert good_path.kind is OutcomeKind.RESOLVED
    assert good_path.resolved is True
    assert [field.name for field in good_path.fields] == ["Child", "Value"]
    assert good_path.outcome.path == ("Child", "Value")
    assert good_path.outcome.datatype == "integer"
    assert good_path.outcome.const is False
    assert good_path.outcome.state is False
    assert good_path.owner == RecordOwner(unit="LibA.s", library="LibA", kind=RecordOwnerKind.LOCAL)

    wrong_path = graph.lookup_field_path("Outer", ["Child", "Other"], owner=owner_a)
    assert wrong_path.kind is OutcomeKind.UNRESOLVED
    assert wrong_path.reason is OutcomeReason.UNKNOWN_FIELD
    assert [field.name for field in wrong_path.fields] == ["Child"]
    assert wrong_path.outcome.path == ("Child", "Other")
    assert wrong_path.outcome.field == "Other"


def test_field_path_handles_empty_scalar_unknown_and_ambiguous_cases() -> None:
    graph = RecordGraph.from_datatypes(
        [
            _record("Rec", _var("A", "B"), _var("Count", "integer")),
            _record("B", _var("Value", "real")),
            _record("Dup", _var("X", "integer")),
            _record("Dup", _var("Y", "integer")),
        ]
    )
    empty = graph.lookup_field_path("Rec", [], owner=RecordOwner(kind=RecordOwnerKind.LOCAL))
    assert empty.kind is OutcomeKind.RESOLVED
    assert empty.fields == ()
    assert empty.owner == RecordOwner(kind=RecordOwnerKind.LOCAL)
    scalar_empty = graph.lookup_field_path(ScalarDatatype.INTEGER, [])
    assert scalar_empty.outcome.target == "integer"

    scalar_owner = graph.lookup_field_path(ScalarDatatype.INTEGER, ["Field"], unit="Unknown.s")
    assert scalar_owner.kind is OutcomeKind.UNRESOLVED
    assert scalar_owner.reason is OutcomeReason.UNKNOWN_FIELD
    assert scalar_owner.outcome.path == ("Field",)

    missing = graph.lookup_field_path("Rec", ["A", "Missing"])
    assert missing.kind is OutcomeKind.UNRESOLVED
    assert missing.reason is OutcomeReason.UNKNOWN_FIELD
    assert missing.outcome.path == ("A", "Missing")
    assert missing.owner == RecordOwner(kind=RecordOwnerKind.LOCAL)

    unknown = graph.lookup_field_path("NoSuch", ["Value"])
    assert unknown.kind is OutcomeKind.UNPROVEN
    assert unknown.reason is OutcomeReason.UNKNOWN_DATATYPE

    ambiguous = graph.lookup_field_path("Dup", ["X"])
    assert ambiguous.kind is OutcomeKind.AMBIGUOUS
    assert ambiguous.outcome.field == "X"
    assert ambiguous.outcome.path == ("X",)
    assert len(ambiguous.candidates) == 2

    scalar_then_field = graph.lookup_field_path("Rec", ["Count", "Deep"])
    assert scalar_then_field.kind is OutcomeKind.UNRESOLVED
    assert scalar_then_field.reason is OutcomeReason.UNKNOWN_FIELD
    assert scalar_then_field.outcome.path == ("Count", "Deep")


def test_field_path_preserves_inheritance_across_nested_dependency_owner_switch() -> None:
    inner = _record("Inner", _var("A", "integer"), origin_file="LibA.s", origin_lib="LibA")
    outer = _record("Outer", _var("Child", "Inner"), origin_file="LibB.s", origin_lib="LibB")
    graph = RecordGraph.from_datatypes([], fallback=[inner, outer])

    first = graph.lookup_field_path("Outer", ["Child"])
    assert first.kind is OutcomeKind.INHERITED
    assert first.outcome.inherited_from is not None
    assert first.outcome.inherited_from.unit == "LibB.s"

    nested = graph.lookup_field_path("Outer", ["Child", "A"])
    assert nested.kind is OutcomeKind.INHERITED
    assert nested.outcome.inherited_from is not None
    assert nested.outcome.inherited_from.unit == "LibB.s"
    assert [field.name for field in nested.fields] == ["Child", "A"]


def test_repeated_lookups_reuse_public_record_and_fields() -> None:
    graph = RecordGraph.from_datatypes([_record("Outer", _var("Count", "integer"), _var("Flag", "boolean"))])

    first = graph.lookup_record("Outer")
    second = graph.lookup_record("outer")
    assert first.record is not None
    assert second.record is not None
    assert first.record is second.record
    assert first.record.fields is second.record.fields
    assert first.record.field("Count") is second.record.field("count")

    field_one = graph.lookup_field("Outer", "Count")
    field_two = graph.lookup_field("OUTER", "count")
    assert field_one.record is first.record
    assert field_one.field is first.record.fields[0]
    assert field_one.field is field_two.field


def test_public_record_cache_keeps_graph_owner_mappings_isolated() -> None:
    record_def = RecordDef(
        name="Shared",
        fields_by_key={"VALUE": FieldDef(name="Value", datatype=ScalarDatatype.INTEGER)},
        owner=("unit", "Main", None),
    )
    owner_a = RecordOwner(unit="UnitA", library="LibA", kind=RecordOwnerKind.UNIT)
    owner_b = RecordOwner(unit="UnitB", library="LibB", kind=RecordOwnerKind.UNIT)
    graph_a = record_graph_from_core(TypeGraph({"SHARED": record_def}, public_owners={("unit", "Main", None): owner_a}))
    graph_b = record_graph_from_core(TypeGraph({"SHARED": record_def}, public_owners={("unit", "Main", None): owner_b}))

    resolved_a = graph_a.lookup_record("Shared")
    resolved_b = graph_b.lookup_record("Shared")
    assert resolved_a.record is not None
    assert resolved_b.record is not None
    assert resolved_a.record is not resolved_b.record
    assert resolved_a.record.owner == owner_a == resolved_a.owner
    assert resolved_b.record.owner == owner_b == resolved_b.owner
    assert resolved_a.record.fields[0] is not resolved_b.record.fields[0]
    assert graph_a.lookup_record("Shared").record is resolved_a.record


def test_context_graph_uses_its_own_public_record_cache() -> None:
    graph = RecordGraph.from_datatypes([_record("Rec", _var("Value", "integer"))])
    original = graph.lookup_record("Rec").record
    assert original is not None

    context = canonical_record_graph_core(graph).with_context_owners((("unit", "caller", None),))
    context_graph = record_graph_from_core(context)
    context_record = context_graph.lookup_record("Rec").record
    assert context_record is not None
    assert context_record is not original
    assert context_record.owner == original.owner
    assert context_record.field_names == original.field_names
    assert context_graph.lookup_record("Rec").record is context_record
    assert graph.lookup_record("Rec").record is original


def test_cached_lookups_preserve_inherited_ambiguous_and_unproven_outcomes() -> None:
    dependency = _record("Loaded", _var("Value", "integer", state=True), origin_file="Lib.s", origin_lib="Lib")
    duplicate_a = _record("Dup", _var("Left", "integer"), span=_span(10))
    duplicate_b = _record("Dup", _var("Right", "boolean"), span=_span(50))
    graph = RecordGraph.from_datatypes([duplicate_a, duplicate_b], fallback=[dependency])

    inherited_one = graph.lookup_record("Loaded")
    inherited_two = graph.lookup_record("Loaded")
    assert inherited_one.kind is OutcomeKind.INHERITED
    assert inherited_two.kind is OutcomeKind.INHERITED
    assert inherited_one.record is inherited_two.record
    assert inherited_one.outcome == inherited_two.outcome
    assert inherited_one.record is not None
    assert inherited_one.record.field_names == ("Value",)
    field_one = graph.lookup_field("Loaded", "Value")
    field_two = graph.lookup_field("Loaded", "Value")
    assert field_one.kind is OutcomeKind.INHERITED
    assert field_one.record is inherited_one.record
    assert field_one.field is field_two.field

    ambiguous_one = graph.lookup_record("Dup")
    ambiguous_two = graph.lookup_record("Dup")
    assert ambiguous_one.kind is OutcomeKind.AMBIGUOUS
    assert ambiguous_two.kind is OutcomeKind.AMBIGUOUS
    assert ambiguous_one.record is None
    assert ambiguous_one.outcome == ambiguous_two.outcome
    assert len(ambiguous_one.candidates) == 2
    ambiguous_field = graph.lookup_field("Dup", "Left")
    assert ambiguous_field.kind is OutcomeKind.AMBIGUOUS
    assert ambiguous_field.field is None

    partial = record_graph_from_core(TypeGraph.from_datatypes((), visibility_incomplete=True))
    complete = record_graph_from_core(TypeGraph.from_datatypes(()))
    partial_one = partial.lookup_record("BooleanSignal")
    partial_two = partial.lookup_record("BooleanSignal")
    assert partial_one.record is not None
    assert partial_two.record is partial_one.record
    assert partial_one.record.shape.kind is RecordShapeKind.UNTRANSCRIBED
    assert partial_one.record.shape.shape_known is False
    assert partial_one.record.fields == ()
    assert partial_one.record.owner == RecordOwner(kind=RecordOwnerKind.BUILTIN)
    unproven = partial.lookup_field("BooleanSignal", "Value")
    assert unproven.kind is OutcomeKind.UNPROVEN
    assert unproven.reason is OutcomeReason.UNMODELED_RECORD
    assert unproven.record is partial_one.record
    complete_record = complete.lookup_record("BooleanSignal").record
    assert complete_record is not None
    assert complete_record is not partial_one.record
    assert complete_record.shape.kind is RecordShapeKind.BUILTIN
    assert complete_record.field_names != ()


def test_public_record_cache_rebuilds_after_field_mapping_mutation() -> None:
    graph = RecordGraph.from_datatypes([_record("Mutable", _var("First", "integer"), _var("Second", "boolean"))])
    record_def = canonical_record_graph_core(graph).record("Mutable")
    assert record_def is not None
    initial = graph.lookup_record("Mutable").record
    assert initial is not None
    assert initial.field_names == ("First", "Second")

    record_def.fields_by_key["FIRST"] = FieldDef(name="First", datatype=ScalarDatatype.REAL)
    replaced = graph.lookup_record("Mutable").record
    assert replaced is not None
    assert replaced is not initial
    assert replaced.field_names == ("First", "Second")
    replaced_first = replaced.field("First")
    assert replaced_first is not None
    assert replaced_first.datatype is ScalarDatatype.REAL

    record_def.fields_by_key["THIRD"] = FieldDef(name="Third", datatype=ScalarDatatype.STRING)
    extended = graph.lookup_record("Mutable").record
    assert extended is not None
    assert extended is not replaced
    assert extended.field_names == ("First", "Second", "Third")

    record_def.fields_by_key.clear()
    record_def.fields_by_key.update({"THIRD": FieldDef(name="Third", datatype=ScalarDatatype.STRING)})
    reordered = graph.lookup_record("Mutable").record
    assert reordered is not None
    assert reordered is not extended
    assert reordered.field_names == ("Third",)
    assert graph.lookup_record("Mutable").record is reordered


def test_unproven_incomplete_record_cache_is_bounded() -> None:
    record_defs = {
        f"BUILTIN{index}": RecordDef(
            name=f"Builtin{index}",
            fields_by_key={},
            owner=("builtin", None, None),
        )
        for index in range(PUBLIC_RECORD_CACHE_LIMIT + 1)
    }
    graph = record_graph_from_core(TypeGraph(record_defs, visibility_incomplete=True))
    core = canonical_record_graph_core(graph)
    for name in record_defs:
        resolution = graph.lookup_record(name)
        assert resolution.record is not None
        assert resolution.record.shape.kind is RecordShapeKind.UNTRANSCRIBED
        assert resolution.record.fields == ()
    assert len(core._unproven_records) == PUBLIC_RECORD_CACHE_LIMIT


def test_public_record_cache_is_bounded_and_evicts_least_recent() -> None:
    records: dict[str, RecordDef] = {}

    def resolver(type_name: str, owner: tuple[str | None, str | None, str | None]) -> RecordDef:
        del owner
        record = records.get(type_name)
        if record is None:
            record = RecordDef(
                name=type_name,
                fields_by_key={"VALUE": FieldDef(name="Value", datatype=ScalarDatatype.INTEGER)},
                owner=("unit", "Unit", None),
            )
            records[type_name] = record
        return record

    graph = record_graph_from_core(
        TypeGraph.from_datatypes(
            (),
            record_resolver=resolver,
            extra_owners=(("unit", "Unit", None),),
        )
    )
    core = canonical_record_graph_core(graph)
    limit = PUBLIC_RECORD_CACHE_LIMIT
    assert limit > 1

    cached_records: list[RecordType] = []
    for index in range(limit):
        resolution = graph.lookup_record(f"Rec{index}", unit="Unit")
        assert resolution.record is not None
        cached_records.append(resolution.record)
    assert len(core._public_record_cache) == limit

    assert graph.lookup_record("Rec0", unit="Unit").record is cached_records[0]
    added = graph.lookup_record("RecNew", unit="Unit")
    assert added.record is not None
    assert len(core._public_record_cache) == limit
    assert graph.lookup_record("Rec0", unit="Unit").record is cached_records[0]
    rebuilt_first = graph.lookup_record("Rec1", unit="Unit").record
    assert rebuilt_first is not None
    assert rebuilt_first is not cached_records[1]
    assert rebuilt_first.field_names == ("Value",)


def test_dynamic_resolver_public_records_stay_bounded_and_never_reuse_stale_ids() -> None:
    calls = 0

    def resolver(type_name: str, owner: tuple[str | None, str | None, str | None]) -> RecordDef:
        nonlocal calls
        del owner
        calls += 1
        return RecordDef(
            name=type_name,
            fields_by_key={"VALUE": FieldDef(name="Value", datatype=f"Type{calls}")},
            owner=("unit", "Unit", None),
        )

    graph = record_graph_from_core(
        TypeGraph.from_datatypes(
            (),
            record_resolver=resolver,
            extra_owners=(("unit", "Unit", None),),
        )
    )
    core = canonical_record_graph_core(graph)
    for _ in range(PUBLIC_RECORD_CACHE_LIMIT + 8):
        resolution = graph.lookup_record("Rec", unit="Unit")
        assert resolution.record is not None
        field = resolution.record.field("Value")
        assert field is not None
        assert field.datatype == f"Type{calls}"
    assert calls == PUBLIC_RECORD_CACHE_LIMIT + 8
    assert len(core._public_record_cache) == PUBLIC_RECORD_CACHE_LIMIT


def test_public_signatures_do_not_name_internal_owner_types() -> None:
    methods = (
        RecordGraph.lookup_record,
        RecordGraph.lookup_field,
        RecordGraph.lookup_field_path,
        RecordGraph.from_datatypes,
    )
    for method in methods:
        signature = str(inspect.signature(method))
        assert "OwnerKey" not in signature
        assert "RecordDef" not in signature
        assert "RecordResolver" not in signature
