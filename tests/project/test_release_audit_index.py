"""Regression tests for release-audit project index issues."""

from __future__ import annotations

import pytest

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import DataType, ScalarDatatype
from sattline_parser.models.identifiers import IdentifierSegment
from sattline_parser.project import (
    ProjectIndex,
    SattLineProgram,
    SattLineProject,
    SymbolKind,
    UnresolvedReason,
)
from sattline_parser.project import index as index_module
from sattline_parser.project.semantic_facts import _FactBuilder


def _source(
    name: str,
    *,
    typedefs: tuple[str, ...] = (),
    locals_: tuple[str, ...] = (),
    code: tuple[str, ...] = (),
) -> str:
    typedef_block = f"TYPEDEFINITIONS\n{''.join(typedefs)}" if typedefs else ""
    local_block = f"LOCALVARIABLES\n{''.join(locals_)}" if locals_ else ""
    module_code = (
        "ModuleCode\n   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        + "".join(f"      {line}\n" for line in code)
        if code
        else ""
    )
    return (
        '"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        f'"Program date: 2026-06-19-12:00:00.000, name: {name}"\n\n'
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n\n"
        f"{typedef_block}"
        f"{local_block}"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        f"{module_code}"
        "ENDDEF (*BasePicture*);\n"
    )


def test_nested_external_record_fields_resolve_in_defining_unit() -> None:
    core_source = _source(
        "Core",
        typedefs=("   Inner = RECORD DateCode_ 1\n      Amount: real;\n   ENDDEF (*Inner*);\n",),
    )
    library_a_source = _source(
        "LibraryA",
        typedefs=("   Outer = RECORD DateCode_ 1\n      Item: Inner;\n   ENDDEF (*Outer*);\n",),
    )
    library_b_source = _source(
        "LibraryB",
        typedefs=("   Inner = RECORD DateCode_ 1\n      Amount: boolean;\n   ENDDEF (*Inner*);\n",),
    )
    main_source = _source(
        "Main",
        locals_=(
            "   Data: Outer;\n"
            "   Sink: real := 0.0;\n"
            "   Jch: JChannelType;\n"
            "   TimeVal: Time;\n"
            "   TagIndex: integer := -1;\n"
            "   Status: integer := 0;\n",
        ),
        code=(
            "Sink = Abs(Data.Item.Amount);",
            'WriteJournalEntry(Jch, "LayoutTag", TimeVal, Data, TagIndex, Status);',
        ),
    )
    project = SattLineProject.from_programs(
        {
            "Core": SattLineProgram(name="Core", code=parse_source_text(core_source)),
            "LibraryA": SattLineProgram(
                name="LibraryA",
                code=parse_source_text(library_a_source),
                dependencies=("Core",),
            ),
            "LibraryB": SattLineProgram(name="LibraryB", code=parse_source_text(library_b_source)),
            "Main": SattLineProgram(
                name="Main",
                code=parse_source_text(main_source),
                dependencies=("LibraryA", "LibraryB"),
            ),
        }
    )
    index = project.index

    amount_definitions = index.definitions_of("Amount")
    core_amount = next(definition for definition in amount_definitions if definition.owner == "CORE")
    library_b_amount = next(definition for definition in amount_definitions if definition.owner == "LIBRARYB")
    assert core_amount.datatype == "real"
    assert library_b_amount.datatype == "boolean"

    amount_ref = index.usages_of("Data.Item.Amount")[0]
    assert amount_ref.target_key == core_amount.key
    assert amount_ref.unresolved_reason is None

    abs_call = next(call for call in index.calls_by_name("Abs") if call.program == "Main")
    assert abs_call.argument_facts[0].datatype == "real"
    assert abs_call.argument_facts[0].reference_key == core_amount.key

    layout = _FactBuilder.create((), index.definitions).make_layout(index._type_graph("Main"), "Outer", "MAIN")
    assert layout is not None
    assert layout.record_name == "Outer"
    assert layout.definition_key == index.definitions_of("Outer")[0].key
    assert [(component.name, component.datatype) for component in layout.components] == [("Item.Amount", "real")]
    assert [component.definition_key for component in layout.components] == [core_amount.key]
    assert layout.complete is True

    journal_layout = next(
        fact.layout
        for fact in index.journal_facts.layouts
        if fact.call.program == "Main" and fact.layout.record_name == "Outer"
    )
    assert [(component.name, component.datatype) for component in journal_layout.components] == [
        ("Item.Amount", "real")
    ]
    assert [component.definition_key for component in journal_layout.components] == [core_amount.key]
    assert journal_layout.complete is True


def _moduletype_source(name: str, *, moduletypes: tuple[str, ...]) -> str:
    return _source(name, typedefs=moduletypes)


def _moduletype(name: str, datecode: int, *, private: bool = False) -> str:
    marker = "PRIVATE_ " if private else ""
    return (
        f"   {name} = {marker}MODULEDEFINITION DateCode_ {datecode}\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        f"   ENDDEF (*{name}*);\n"
    )


def test_private_marked_moduletypes_remain_visible_in_merge_definitions() -> None:
    project = SattLineProject.from_programs(
        {
            "Last": SattLineProgram(
                name="Last",
                code=parse_source_text(
                    _moduletype_source("Last", moduletypes=(_moduletype("SharedType", 1, private=True),))
                ),
            ),
            "First": SattLineProgram(
                name="First",
                code=parse_source_text(_moduletype_source("First", moduletypes=(_moduletype("SharedType", 2),))),
            ),
            "Main": SattLineProgram(
                name="Main",
                code=parse_source_text(
                    _moduletype_source(
                        "Main",
                        moduletypes=(
                            _moduletype("OwnHidden", 7, private=True),
                            _moduletype("PublicType", 8),
                        ),
                    )
                ),
                dependencies=("First", "Last"),
            ),
        }
    )
    index = project.index
    main_view = index.target_view("Main")
    main_merge = index.ordered_merge_view("Main")

    assert main_view.lookup_moduletype("SharedType") is not None
    assert main_view.lookup_moduletype("OwnHidden") is not None
    assert main_view.lookup_moduletype("PublicType") is not None
    assert {definition.name for definition in main_view.moduletypes} == {"OwnHidden", "PublicType", "SharedType"}

    shared_entries = [
        entry
        for entry in main_merge.entries
        if entry.definition.kind is SymbolKind.MODULETYPE and entry.definition.name == "SharedType"
    ]
    assert [entry.owner for entry in shared_entries] == ["LAST", "FIRST"]
    assert [entry.selected for entry in shared_entries] == [True, False]
    assert shared_entries[1].shadowed_by == shared_entries[0].definition.key
    assert any(definition.name == "SharedType" for definition in main_view.visible_definitions)
    assert index.target_visible_definitions("Main") == main_view.visible_definitions
    assert {definition.name for definition in main_view.visible_definitions} >= {
        "OwnHidden",
        "PublicType",
        "SharedType",
    }
    assert {definition.owner for definition in index.definitions_of("SharedType", kind=SymbolKind.MODULETYPE)} == {
        "FIRST",
        "LAST",
    }

    selected_moduletype_names = {definition.name for definition in main_view.moduletypes}
    assert selected_moduletype_names == {"OwnHidden", "PublicType", "SharedType"}
    assert {
        definition.name for definition in main_merge.selected if definition.kind is SymbolKind.MODULETYPE
    } == selected_moduletype_names
    assert {
        definition.name for definition in main_view.visible_definitions if definition.kind is SymbolKind.MODULETYPE
    } == selected_moduletype_names

    last_view = index.target_view("Last")
    assert last_view.lookup_moduletype("SharedType") is not None
    assert any(definition.name == "SharedType" for definition in last_view.visible_definitions)
    last_merge = index.ordered_merge_view("Last")
    assert [
        entry.selected
        for entry in last_merge.entries
        if entry.definition.kind is SymbolKind.MODULETYPE and entry.definition.name == "SharedType"
    ] == [True]


def test_generated_sequence_fields_resolve_to_builtin_definitions() -> None:
    sequence_source = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: SeqUnit"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   StartCmd: boolean := False;
   Flag: boolean := False;
   Output: integer := 0;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   SEQUENCE Phase (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP StartStep
      SEQTRANSITION TrStart WAIT_FOR StartCmd AND Running.X AND StartStep.X AND Phase.Reset
      SEQSTEP Running
         ACTIVECODE
            Flag = Running.X;
            Output = StartStep.T;
   ENDSEQUENCE
ENDDEF (*BasePicture*);
"""
    project = SattLineProject.from_programs(
        {"SeqUnit": SattLineProgram(name="SeqUnit", code=parse_source_text(sequence_source))}
    )
    index = project.index

    running_refs = index.usages_of("Running.X")
    assert len(running_refs) == 2
    assert all(reference.target_key is not None for reference in running_refs)
    assert all(reference.unresolved_reason is None for reference in running_refs)
    running_target_key = running_refs[0].target_key
    assert running_target_key is not None
    assert {reference.target_key for reference in running_refs} == {running_target_key}
    running_field = index.definition(running_target_key)
    assert running_field is not None
    assert running_field.kind is SymbolKind.FIELD
    assert running_field.name == "X"
    assert running_field.datatype == "boolean"
    assert len(index.references_to(running_field.key)) == 2
    assert len({definition.key for definition in index.definitions}) == len(index.definitions)

    expected_fields = {
        "StartStep.X": "boolean",
        "Phase.Reset": "boolean",
        "StartStep.T": "integer",
    }
    resolved_keys: dict[str, str] = {}
    for usage, datatype in expected_fields.items():
        reference = index.usages_of(usage)[0]
        assert reference.target_key is not None
        assert reference.unresolved_reason is None
        definition = index.definition(reference.target_key)
        assert definition is not None
        assert definition.kind is SymbolKind.FIELD
        assert definition.datatype == datatype
        assert definition.owner == running_field.owner
        assert definition in index.definitions
        assert definition in index.definitions_of(definition.name)
        assert definition.name in index.defined_names(kind=SymbolKind.FIELD)
        resolved_keys[usage] = definition.key

    field_keys = {definition.key for definition in index.definitions_of("X", kind=SymbolKind.FIELD)}
    assert field_keys == {running_field.key, resolved_keys["StartStep.X"]}

    rebuilt = ProjectIndex(project.programs())
    assert [(definition.key, definition.owner, definition.datatype) for definition in rebuilt.definitions] == [
        (definition.key, definition.owner, definition.datatype) for definition in index.definitions
    ]


def test_builtin_field_helpers_cover_quoted_and_missing_segments() -> None:
    record = index_module._builtin_record_fields("StepStatus")
    assert record is not None
    spec = index_module._builtin_field_spec(record, IdentifierSegment("'X'", quoted=True))
    assert spec is not None
    assert spec[0] == "StepStatus"
    assert spec[1] == "X"
    assert isinstance(spec[2], ScalarDatatype)
    assert spec[2].value == "boolean"
    assert index_module._builtin_field_spec(record, IdentifierSegment("Nope")) is None


def test_datatype_owner_lookup_falls_back_for_unmapped_datatypes() -> None:
    datatype = DataType(
        name="Rec",
        description=None,
        datecode=None,
        origin_file="Origin.s",
        origin_lib="Lib",
    )
    owner_of = index_module._datatype_owner_lookup({})
    assert owner_of(datatype, True) == ("local", "Origin.s", "Lib")
    assert owner_of(datatype, False) == ("external", "Origin.s", "Lib")


def test_project_record_resolver_rejects_non_unit_or_missing_owner() -> None:
    project = SattLineProject.from_programs(
        {
            "Main": SattLineProgram(
                name="Main",
                code=parse_source_text(
                    _source("Main", typedefs=("   Rec = RECORD DateCode_ 1\n      X: integer;\n   ENDDEF (*Rec*);\n",))
                ),
            )
        }
    )
    index = project.index
    assert index._project_record_resolver("Rec", ("local", None, None)) is None
    assert index._project_record_resolver("Rec", ("unit", None, None)) is None
    with pytest.raises(KeyError, match="no loaded program"):
        index.type_graph("Missing")
    with pytest.raises(KeyError, match="no loaded program"):
        index._type_graph("Missing")


def test_nested_builtin_record_fields_and_unknown_field_reports() -> None:
    source = _source(
        "BuiltinNested",
        locals_=("   Analog: AnalogSignalIn;\n   Step: StepStatus;\n   Missing: NoSuchRecord;\n   Sink: real;\n",),
        code=(
            "Sink = Analog.Parameters.Max;",
            "Sink = Analog.Parameters.Nope;",
            "Sink = Step.Nope;",
            "Sink = Missing.Field;",
        ),
    )
    index = SattLineProject.from_programs(
        {"BuiltinNested": SattLineProgram(name="BuiltinNested", code=parse_source_text(source))}
    ).index
    max_ref = index.usages_of("Analog.Parameters.Max")[0]
    assert max_ref.unresolved_reason is None
    assert max_ref.target_key is not None
    max_definition = index.definition(max_ref.target_key)
    assert max_definition is not None
    assert max_definition.name == "Max"
    assert max_definition.datatype == "real"
    assert index.usages_of("Analog.Parameters.Nope")[0].unresolved_reason is UnresolvedReason.UNKNOWN_FIELD
    assert index.usages_of("Step.Nope")[0].unresolved_reason is UnresolvedReason.UNKNOWN_FIELD
    assert index.usages_of("Missing.Field")[0].unresolved_reason is UnresolvedReason.UNKNOWN_DATATYPE


def test_nested_builtin_record_unknown_mid_type_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    real_lookup = index_module._builtin_record_fields

    def fake_lookup(name: str) -> index_module._BuiltinRecordFields | None:
        if name.casefold() == "signalpar":
            return None
        return real_lookup(name)

    monkeypatch.setattr(index_module, "_builtin_record_fields", fake_lookup)
    source = _source(
        "BuiltinBroken",
        locals_=("   Analog: AnalogSignalIn;\n   Sink: real;\n",),
        code=("Sink = Analog.Parameters.Max;",),
    )
    index = SattLineProject.from_programs(
        {"BuiltinBroken": SattLineProgram(name="BuiltinBroken", code=parse_source_text(source))}
    ).index
    assert index.usages_of("Analog.Parameters.Max")[0].unresolved_reason is UnresolvedReason.UNKNOWN_DATATYPE
