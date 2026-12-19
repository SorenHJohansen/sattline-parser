"""Validation scan order, numeric range merging, and per-load context tests."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, dataclass
from types import MappingProxyType

import pytest

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    Equation,
    IntLiteral,
    ModuleCode,
    ModuleDef,
    ModuleTypeDef,
    Variable,
)
from sattline_parser.models.clauses import ClippingClause, NestedClipping, NestedClippingValue
from sattline_parser.models.expressions import Assignment, BinOp, VarRef
from sattline_parser.names import fold_identifier
from sattline_parser.validation import context as context_module
from sattline_parser.validation import validate_basepicture
from sattline_parser.validation import validator as validator_module
from sattline_parser.validation.context import ValidationLoadContext
from sattline_parser.validation.scope_builder import ScopeBuilder
from sattline_parser.validation.type_graph import OwnerKey, RecordDef
from sattline_parser.validation.validator import validate_moduletype_definitions

_HEADER = """\"Syntax version 2.23"
"Original file date: ---"
"Program date: ---, name: {name}"
"""


def _program(
    *,
    name: str = "Main",
    typedefs: str = "",
    locals_block: str = "",
    body: str = "",
    module_def_extra: str = "",
    code: str = "",
    args: str = "",
) -> BasePicture:
    source = (
        _HEADER.format(name=name)
        + f"BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0{args} ) : MODULEDEFINITION DateCode_ 1\n"
        + typedefs
        + locals_block
        + body
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + module_def_extra
        + code
        + "ENDDEF (*BasePicture*);\n"
    )
    return parse_source_text(source, log_failures=False)


def _record(name: str, field_type: str = "integer") -> str:
    return f"   {name} = RECORD DateCode_ 1\n      Value: {field_type};\n   ENDDEF (*{name}*);\n"


def _moduletype(name: str) -> str:
    return (
        f"   {name} = MODULEDEFINITION DateCode_ 1\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        f"   ENDDEF (*{name}*);\n"
    )


def test_numeric_range_diagnostics_keep_pass_order_and_source_order() -> None:
    source = (
        _HEADER.format(name="OrderProbe")
        + "BasePicture Invocation ( 1.0E39 , 0.0 , 0.0 , 1.0 , 1.0 Layer_ = 2147483648 ) "
        ": MODULEDEFINITION DateCode_ 1\n"
        "TYPEDEFINITIONS\n"
        "   Dup = RECORD DateCode_ 1\n"
        "      BigField: integer := 1.0E39;\n"
        "   ENDDEF (*Dup*);\n"
        "   Dup = RECORD DateCode_ 1\n"
        "      BadField: NotAType;\n"
        "   ENDDEF (*Dup*);\n"
        "LOCALVARIABLES\n"
        "   VeryLongLocalVariableName: integer := 0;\n"
        "   Bad: NotAType;\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 ) Grid = 1.0E39\n"
        "ModuleCode\n"
        "   EQUATIONBLOCK E COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 Layer_ = 2147483648 :\n"
        "      Bad = MissingVar + 999999999999;\n"
        "      Bad = true;\n"
        "ENDDEF (*BasePicture*);\n"
    )
    diagnostics = validate_basepicture(parse_source_text(source, log_failures=False))

    assert [
        (diagnostic.code.value, diagnostic.span.line if diagnostic.span else None) for diagnostic in diagnostics
    ] == [
        ("SL-V038", 13),
        ("SL-V001", 9),
        ("SL-V059", 18),
        ("SL-V059", 19),
        ("SL-V059", 16),
        ("SL-V059", 7),
        ("SL-V059", 4),
        ("SL-V059", 4),
        ("SL-V020", 14),
        ("SL-V020", 10),
        ("SL-V019", 19),
        ("SL-V029", 20),
    ]
    numeric = [diagnostic for diagnostic in diagnostics if diagnostic.code.value == "SL-V059"]
    assert [diagnostic.span.column for diagnostic in numeric if diagnostic.span is not None] == [61, 26, 55, 28, 26, 66]
    assert "2147483648" in numeric[0].message
    assert "999999999999" in numeric[1].message
    assert "1.0E39" in numeric[2].message


def test_numeric_scan_reports_a_clamped_literal_without_written_text_once() -> None:
    literal = IntLiteral(2147483647, None, True, None)
    shared = BinOp(literal, "+", literal)
    picture = BasePicture(
        header=_program().header,
        modulecode=ModuleCode(equationblocks=[Equation(name="E", code=[Assignment(VarRef("Bad"), shared)])]),
    )
    diagnostics = [d for d in validate_basepicture(picture) if d.code.value == "SL-V059"]

    assert len(diagnostics) == 1
    assert diagnostics[0].message == (
        "The numeric literal 2147483647 is outside the supported 32-bit integer or real range and was clamped"
    )
    assert diagnostics[0].span is None


def test_numeric_only_scan_visits_graphics_properties_without_depth_walk() -> None:
    picture = _program(
        module_def_extra=("GraphObjects :\n   RectangleObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 ) Layer_ = 2147483648\n"),
    )
    diagnostics = [d for d in validate_basepicture(picture, check_depth=False) if d.code.value == "SL-V059"]

    assert len(diagnostics) == 1
    assert "2147483648" in diagnostics[0].message


def test_depth_scan_revisits_a_shared_tail_path_without_repeating_diagnostics() -> None:
    picture = _program(
        locals_block="LOCALVARIABLES\n   InputValue: integer := 0;\n",
        module_def_extra=(
            "InteractObjects :\n"
            "   TextBox_ ( -0.8 , 0.9 ) ( 0.8 , 0.7 )\n"
            "      Int_Value\n"
            "      Variable = 0 : (InputValue > 0)\n"
        ),
    )

    assert validate_basepicture(picture) == ()


def test_depth_scan_skips_a_redundant_container_revisit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @dataclass(frozen=True, slots=True)
    class Pair:
        first: object
        second: object
        third: object = None

    @dataclass(frozen=True, slots=True)
    class Wrap:
        child: object

    shared = [1]
    node = Wrap(shared)
    deep_container = Wrap(Wrap(Wrap(shared)))
    root = Pair(
        first=Wrap(Wrap(node)),
        second=deep_container,
        third=node,
    )

    def is_node(value: object, _cache: dict[type, bool]) -> bool:
        return isinstance(value, (Pair, Wrap))

    monkeypatch.setattr(validator_module, "_is_tree_node", is_node)

    assert validator_module._scan_depth_and_numeric_literals(root) == []


def test_depth_scan_visits_nonnodes_without_counting_them_as_depth() -> None:
    clipping = ClippingClause(
        bounds=((-1.0, -1.0), (1.0, 1.0)),
        corner_clippings=(
            (
                NestedClipping(
                    values=(
                        NestedClippingValue(
                            IntLiteral(2147483647, None, True, "2147483648"),
                        ),
                    )
                ),
            ),
            (),
        ),
    )
    picture = BasePicture(
        header=_program().header,
        moduledef=ModuleDef(clipping=clipping),
    )
    diagnostics = validate_basepicture(picture)

    assert [diagnostic.code.value for diagnostic in diagnostics] == ["SL-V059"]
    assert "2147483648" in diagnostics[0].message


def test_validate_basepicture_builds_fresh_standalone_context_per_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    constructs = 0
    original = context_module.ValidationLoadContext

    class CountingContext(original):
        def __init__(self) -> None:
            nonlocal constructs
            constructs += 1
            super().__init__()

    picture = _program()
    monkeypatch.setattr(validator_module, "ValidationLoadContext", CountingContext)

    assert validate_basepicture(picture) == ()
    assert validate_basepicture(picture) == ()
    assert constructs == 2


def test_scope_builder_without_precomputed_declarations_still_builds() -> None:
    picture = _program(
        typedefs="TYPEDEFINITIONS\n" + _record("Rec") + "TYPEDEFINITIONS\n" + _moduletype("MT"),
    )
    builder = ScopeBuilder(picture)

    assert builder.build().owner == "Main"
    assert builder.resolve_moduletype("MT").source == "local"


def test_explicit_validation_context_is_reused_for_validation_calls() -> None:
    picture = _program(typedefs="TYPEDEFINITIONS\n" + _record("Rec"), locals_block="LOCALVARIABLES\n   Data: Rec;\n")
    context = ValidationLoadContext()

    first = validate_basepicture(picture, validation_context=context, unit_key="main")
    second = validate_basepicture(picture, validation_context=context, unit_key="main")
    moduletype_result = validate_moduletype_definitions(
        picture,
        picture,
        validation_context=context,
        unit_key="main",
    )

    assert first == second == ()
    assert moduletype_result == ()
    assert len(context._unit_contexts) == 1


def test_validation_load_context_caches_declarations_records_and_contexts() -> None:
    picture = _program(
        typedefs="TYPEDEFINITIONS\n" + _record("Rec") + "TYPEDEFINITIONS\n" + _moduletype("MT"),
    )
    context = ValidationLoadContext()

    first_declarations = context.declarations_for(picture)
    second_declarations = context.declarations_for(picture)
    assert first_declarations[0] is second_declarations[0]
    assert first_declarations[1] is second_declarations[1]

    datatype = first_declarations[0][0]
    record = context.record_def_for(datatype, ("unit", "main", None))
    assert context.record_def_for(datatype, ("unit", "main", None)) is record
    other_owner = context.record_def_for(datatype, ("unit", "other", None))
    assert other_owner is not record
    assert other_owner.owner == ("unit", "other", None)

    unit = context.context_for(
        picture,
        unit_key="main",
        external_datatypes=(),
        external_moduletype_defs=(),
        owner_of=None,
        record_resolver=None,
    )
    assert (
        context.context_for(
            picture,
            unit_key="main",
            external_datatypes=(),
            external_moduletype_defs=(),
            owner_of=None,
            record_resolver=None,
        )
        is unit
    )
    assert isinstance(unit.records, MappingProxyType)
    assert isinstance(unit.moduletypes, MappingProxyType)
    with pytest.raises(FrozenInstanceError):
        unit.__setattr__("local_datatypes", ())

    assert fold_identifier("Rec") in unit.records
    assert fold_identifier("MT") in unit.moduletypes
    assert unit.type_graph.record("Rec") is not None
    assert unit.scopes.build().owner == "Main"

    external_record = DataType(name="Rec", description=None, datecode=None, var_list=[])
    external_type = ModuleTypeDef(name="MT")
    variant = context.context_for(
        picture,
        unit_key="main",
        external_datatypes=(external_record,),
        external_moduletype_defs=(external_type,),
        owner_of=None,
        record_resolver=None,
    )
    assert variant is not unit
    assert variant.records[fold_identifier("Rec")] is datatype
    assert variant.moduletypes[fold_identifier("MT")] is first_declarations[1][0]
    assert (
        context.context_for(
            picture,
            unit_key="other",
            external_datatypes=(),
            external_moduletype_defs=(),
            owner_of=None,
            record_resolver=None,
        )
        is not unit
    )


def test_validation_load_context_removes_duplicate_local_declarations() -> None:
    picture = _program(
        typedefs="TYPEDEFINITIONS\n"
        + _record("Rec")
        + _record("Rec", "boolean")
        + "TYPEDEFINITIONS\n"
        + _moduletype("MT")
        + _moduletype("MT"),
    )
    context = ValidationLoadContext()
    unit = context.context_for(
        picture,
        unit_key="main",
        external_datatypes=(),
        external_moduletype_defs=(),
        owner_of=None,
        record_resolver=None,
    )

    assert fold_identifier("Rec") not in unit.records
    assert fold_identifier("MT") not in unit.moduletypes
    assert unit.declared_datatypes == frozenset({fold_identifier("Rec")})
    assert unit.ambiguous_local_moduletypes == frozenset({fold_identifier("MT")})


def test_validation_load_context_origin_registration_is_owner_aware_and_refuses_ambiguity() -> None:
    context = ValidationLoadContext()
    context.register_unit_origin("ignored", None, "Lib")
    assert context.owner_key_for_origin(None, "Lib") is None

    context.register_unit_origin("a", "Shared.s", "LibA")
    context.register_unit_origin("a", "Shared.s", "LibA")
    assert context.owner_key_for_origin("Shared.s", "LibA") == ("unit", "a", None)
    context.register_unit_origin("b", "Shared.s", "LibB")
    assert context.owner_key_for_origin("Shared.s", "LibB") == ("unit", "b", None)
    assert context.owner_key_for_origin("Shared.s", "LibA") == ("unit", "a", None)

    context.register_unit_origin("b", "Shared.s", "LibA")
    assert context.owner_key_for_origin("Shared.s", "LibA") is None


def test_validation_load_context_external_visibility_is_part_of_the_cache_key() -> None:
    picture = _program(
        typedefs="TYPEDEFINITIONS\n   Local = RECORD DateCode_ 1\n      Value: integer;\n   ENDDEF (*Local*);\n",
        locals_block="LOCALVARIABLES\n   Data: Shared;\n   Sink: integer;\n",
        code="ModuleCode\n   EQUATIONBLOCK E COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n      Sink = Data.Value;\n",
    )
    integer_shared = DataType(
        name="Shared",
        description=None,
        datecode=None,
        var_list=[Variable(name="Value", datatype="integer")],
        origin_file="Lib.s",
        origin_lib="Lib",
    )
    boolean_shared = DataType(
        name="Shared",
        description=None,
        datecode=None,
        var_list=[Variable(name="Value", datatype="boolean")],
        origin_file="Lib.s",
        origin_lib="Lib",
    )
    context = ValidationLoadContext()
    integer_diagnostics = validate_basepicture(
        picture,
        external_datatypes=[integer_shared],
        validation_context=context,
        unit_key="main",
    )
    boolean_diagnostics = validate_basepicture(
        picture,
        external_datatypes=[boolean_shared],
        validation_context=context,
        unit_key="main",
    )

    assert integer_diagnostics == ()
    assert [diagnostic.code.value for diagnostic in boolean_diagnostics] == ["SL-V029"]
    assert len(context._unit_contexts) == 2


def test_builtin_record_catalogue_is_shared_frozen_and_read_only() -> None:
    first = ValidationLoadContext()
    second = ValidationLoadContext()
    assert first._builtin_records is second._builtin_records
    assert isinstance(first._builtin_records, MappingProxyType)
    record = first._builtin_records[fold_identifier("Timer")]
    with pytest.raises(FrozenInstanceError):
        record.name = "Changed"


def test_validation_load_context_callbacks_are_part_of_the_cache_key() -> None:
    picture = _program()
    context = ValidationLoadContext()

    def owner_a(datatype: DataType, local: bool) -> OwnerKey:
        del datatype, local
        return ("unit", "a", None)

    def owner_b(datatype: DataType, local: bool) -> OwnerKey:
        del datatype, local
        return ("unit", "b", None)

    def resolver_a(type_name: str, owner: OwnerKey) -> RecordDef | None:
        del type_name, owner
        return None

    def resolver_b(type_name: str, owner: OwnerKey) -> RecordDef | None:
        del type_name, owner
        return None

    first = context.context_for(
        picture,
        unit_key="main",
        external_datatypes=(),
        external_moduletype_defs=(),
        owner_of=owner_a,
        record_resolver=resolver_a,
    )
    same = context.context_for(
        picture,
        unit_key="main",
        external_datatypes=(),
        external_moduletype_defs=(),
        owner_of=owner_a,
        record_resolver=resolver_a,
    )
    other_owner = context.context_for(
        picture,
        unit_key="main",
        external_datatypes=(),
        external_moduletype_defs=(),
        owner_of=owner_b,
        record_resolver=resolver_a,
    )
    other_resolver = context.context_for(
        picture,
        unit_key="main",
        external_datatypes=(),
        external_moduletype_defs=(),
        owner_of=owner_a,
        record_resolver=resolver_b,
    )
    assert same is first
    assert other_owner is not first
    assert other_resolver is not first
    assert len(context._unit_contexts) == 3


def test_validation_load_context_unhashable_callbacks_use_identity_key() -> None:
    picture = _program()
    context = ValidationLoadContext()

    class _UnhashableOwner:
        def __eq__(self, other: object) -> bool:
            return self is other

        def __call__(self, datatype: DataType, local: bool) -> OwnerKey:
            del datatype, local
            return ("local", None, None)

    owner = _UnhashableOwner()
    first = context.context_for(
        picture,
        unit_key="main",
        external_datatypes=(),
        external_moduletype_defs=(),
        owner_of=owner,
        record_resolver=None,
    )
    same = context.context_for(
        picture,
        unit_key="main",
        external_datatypes=(),
        external_moduletype_defs=(),
        owner_of=owner,
        record_resolver=None,
    )
    assert same is first
    assert len(context._unit_contexts) == 1
