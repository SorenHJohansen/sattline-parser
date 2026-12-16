"""Focused tests for the Wave 6 resolved project introspection."""

from __future__ import annotations

from pathlib import Path

import pytest

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    GraphicsBinding,
    MappingSource,
    ModuleCode,
    ModuleHeader,
    ModuleSection,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    Sequence,
    SingleModule,
    SourceSpan,
    Variable,
)
from sattline_parser.models.expressions import VarRef
from sattline_parser.models.identifiers import IdentifierSegment
from sattline_parser.project import (
    ArgumentKind,
    CallKind,
    DefinitionNamespace,
    DefinitionSelection,
    GraphicsModel,
    GraphicsPathRow,
    GraphicsPictureDisplayRecord,
    LoadMode,
    LoadValidation,
    ModuleNodeKind,
    ProjectIndex,
    ReferenceOrigin,
    SattLineProgram,
    SattLineProject,
    SelectionStatus,
    SymbolKind,
    UnresolvedReason,
    parse_graphics_text,
)
from sattline_parser.project import index as index_module
from sattline_parser.project.index import _TreeRecord, _UnitContext
from sattline_parser.project.models import ProgramFormat
from sattline_parser.validation.scope_builder import ScopeBuilder
from sattline_parser.validation.symbols import Scope, ScopeKind
from sattline_parser.validation.type_graph import TypeGraph

from ._support import write_file


def _header(name: str) -> str:
    return (
        '"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        f'"Program date: 2026-06-19-12:00:00.000, name: {name}"\n\n'
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n\n"
    )


def _footer(code: str = "") -> str:
    module_code = (f"ModuleCode\n   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n{code}") if code else ""
    return f"ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n{module_code}ENDDEF (*BasePicture*);\n"


def _record_source(
    name: str,
    *,
    records: str = "",
    moduletypes: str = "",
    locals_: str = "",
    submodules: str = "",
    code: str = "",
) -> str:
    record_block = f"TYPEDEFINITIONS\n{records}" if records else ""
    moduletype_block = f"TYPEDEFINITIONS\n{moduletypes}" if moduletypes else ""
    return (
        _header(name)
        + record_block
        + moduletype_block
        + (f"LOCALVARIABLES\n{locals_}" if locals_ else "")
        + (f"SUBMODULES\n{submodules}" if submodules else "")
        + _footer(code)
    )


def _write_unit(root: Path, library: str, name: str, source: str, *, dependencies: tuple[str, ...] = ()) -> None:
    directory = root / library
    directory.mkdir(parents=True, exist_ok=True)
    write_file(directory, f"{name}.s", source)
    if dependencies:
        write_file(directory, f"{name}.l", "".join(f"{dependency}\n" for dependency in dependencies))


def _library_project(tmp_path: Path) -> SattLineProject:
    _write_unit(
        tmp_path,
        "LibCore",
        "Core",
        _record_source(
            "Core",
            records=(
                "   InnerRec = RECORD DateCode_ 1\n"
                "      Count: integer := 1;\n"
                "   ENDDEF (*InnerRec*);\n"
                "   OuterRec = RECORD DateCode_ 2\n"
                "      Inner: InnerRec;\n"
                "   ENDDEF (*OuterRec*);\n"
            ),
            moduletypes=(
                "   CoreType = MODULEDEFINITION DateCode_ 1\n"
                "   MODULEPARAMETERS\n"
                "      Speed: real;\n"
                "   ModuleDef\n"
                "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
                "   ENDDEF (*CoreType*);\n"
            ),
        ),
    )
    _write_unit(
        tmp_path,
        "App",
        "Main",
        _record_source(
            "Main",
            locals_=("   Data: OuterRec;\n   SpeedRef: real := 50.0;\n"),
            submodules=(
                "   Pump Invocation\n"
                "      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5\n"
                "       ) : CoreType (\n"
                "      Speed => SpeedRef);\n"
            ),
            code=("      SpeedRef = Abs(Data.Inner.Count);\n      SpeedRef = Abs(SpeedRef);\n"),
        ),
        dependencies=("Core",),
    )
    return SattLineProject.load(
        [tmp_path / "LibCore", tmp_path / "App"],
        LoadMode.DRAFT,
        ("Main",),
        validate=LoadValidation.NONE,
    )


def test_multi_library_definitions_references_and_calls(tmp_path: Path) -> None:
    project = _library_project(tmp_path)
    index = project.index

    core_type = index.definitions_of("CoreType")[0]
    assert core_type.program == "Core"
    assert core_type.library == "LibCore"
    assert core_type.file == "Core.s"
    assert core_type.source == "LibCore/Core.s"
    assert core_type.module_path == ("Core", "TypeDef:CoreType")
    assert core_type.display_path == "Core.TypeDef:CoreType"
    assert core_type.kind is SymbolKind.MODULETYPE

    count = index.definitions_of("Count")[0]
    assert count.kind is SymbolKind.FIELD
    assert count.module_path == ("Core", "TypeDef:InnerRec")
    assert count.field_path == ("Count",)
    assert count.datatype == "integer"
    assert count.initializer == 1
    assert count.library == "LibCore"

    count_refs = index.references_to(count.key)
    assert [reference.text for reference in count_refs] == ["Data.Inner.Count"]
    assert count_refs[0].program == "Main"
    assert count_refs[0].source == "App/Main.s"
    assert count_refs[0].target_key == count.key
    assert count_refs[0].unresolved_reason is None
    assert count_refs[0].module_context == "Main"

    pump_ref = index.usages_of("CoreType")[0]
    assert pump_ref.kind is SymbolKind.MODULETYPE
    assert pump_ref.target_key == core_type.key
    assert pump_ref.source == "App/Main.s"

    abs_calls = index.calls_by_name("abs")
    assert len(abs_calls) == 2
    assert all(call.target == "abs" for call in abs_calls)
    assert all(call.call_kind is CallKind.FUNCTION for call in abs_calls)
    assert all(call.unresolved_reason is None for call in abs_calls)
    nested_call = index.calls_by_file("App/Main.s")[0]
    assert nested_call.argument_facts[0].position == 1
    assert nested_call.argument_facts[0].kind is ArgumentKind.VARIABLE
    assert nested_call.argument_facts[0].direction == "in"
    assert nested_call.argument_facts[0].datatype == "integer"
    assert nested_call.argument_facts[0].reference_key == count.key


def test_library_qualified_positions_and_name_or_suffix_queries(tmp_path: Path) -> None:
    project = _library_project(tmp_path)
    index = project.index
    count = index.definitions_of("Count")[0]
    assert count.span is not None
    found = index.definitions_at("LibCore/Core.s", count.span.line, count.span.column)
    assert count in found
    assert count in index.definitions_by_suffix("Count", kind=SymbolKind.FIELD)
    assert "Count" in index.defined_names(kind=SymbolKind.FIELD)

    reference = index.usages_of("Data.Inner.Count")[0]
    assert reference.span is not None
    at_position = index.references_at("App/Main.s", reference.span.line, reference.span.column)
    assert reference in at_position
    assert reference.span.start >= 0
    assert reference.line == reference.span.line
    assert reference.column == reference.span.column
    assert reference.length == reference.span.end - reference.span.start


def test_alias_dependency_resolution_uses_the_shared_resolver(tmp_path: Path) -> None:
    base_source = _record_source(
        "Base",
        moduletypes=(
            "   AliasType = MODULEDEFINITION DateCode_ 1\n"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ENDDEF (*AliasType*);\n"
        ),
    )
    main_source = _record_source(
        "Main",
        submodules=("   Child Invocation\n      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5\n       ) : AliasType;\n"),
    )
    write_file(tmp_path, "Base.s", base_source)
    write_file(tmp_path, "Main.s", main_source)
    write_file(tmp_path, "Main.l", "AliasBase\n")
    try:
        (tmp_path / "AliasBase.s").symlink_to(tmp_path / "Base.s")
    except (OSError, NotImplementedError):
        pytest.skip("this filesystem cannot create a symlink")
    project = SattLineProject.load([tmp_path], LoadMode.DRAFT, ("Base", "Main"))
    index = project.index

    definition = index.definitions_of("AliasType")[0]
    reference = index.usages_of("AliasType")[0]
    assert reference.program == "Main"
    assert reference.target_key == definition.key
    assert reference.target_key is not None
    assert index.definition(reference.target_key) is definition
    assert definition.owner == "BASE"


def test_module_tree_reports_paths_instances_and_synthetic_typedef_segments() -> None:
    source = _record_source(
        "TreeUnit",
        records=("   Rec = RECORD DateCode_ 1\n      Value: integer;\n   ENDDEF (*Rec*);\n"),
        moduletypes=(
            "   InnerType = MODULEDEFINITION DateCode_ 1\n"
            "   MODULEPARAMETERS\n"
            "      Speed: real;\n"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ENDDEF (*InnerType*);\n"
            "   OuterType = MODULEDEFINITION DateCode_ 2\n"
            "   SUBMODULES\n"
            "      Nested Invocation\n"
            "         ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4\n"
            "          ) : InnerType;\n"
            "      Inline Invocation\n"
            "         ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4\n"
            "          ) : MODULEDEFINITION DateCode_ 3\n"
            "      LOCALVARIABLES\n"
            "         InlineValue: integer := 0;\n"
            "      ModuleDef\n"
            "      ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "      ENDDEF (*Inline*);\n"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ENDDEF (*OuterType*);\n"
        ),
        locals_="   Local: Rec;\n",
        submodules=("   Inst Invocation\n      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5\n       ) : OuterType;\n"),
    )
    program = SattLineProgram(
        name="TreeUnit", code=parse_source_text(source), source_path=Path("/x/Lib/TreeUnit.s"), library="Lib"
    )
    index = SattLineProject.from_programs({"TreeUnit": program}).index
    tree = index.module_tree("TreeUnit")
    nodes = list(tree)
    assert nodes[0].kind is ModuleNodeKind.ROOT
    assert nodes[0].path == ("TreeUnit",)
    assert nodes[0].definition_key == index.definitions_of("TreeUnit", kind=SymbolKind.PROGRAM)[0].key
    assert any(node.path == ("TreeUnit", "TypeDef:Rec") and node.kind is ModuleNodeKind.RECORD for node in nodes)
    assert any(node.path == ("TreeUnit", "TypeDef:OuterType", "Nested") for node in nodes)
    inline = next(node for node in nodes if node.kind is ModuleNodeKind.MODULE and node.name == "Inline")
    assert inline.path == ("TreeUnit", "TypeDef:OuterType", "Inline")
    inline_value = next(node for node in nodes if node.name == "InlineValue")
    assert inline_value.path == ("TreeUnit", "TypeDef:OuterType", "Inline", "InlineValue")
    assert inline_value.definition_key == index.definitions_of("InlineValue")[0].key
    instance = next(node for node in nodes if node.kind is ModuleNodeKind.INSTANCE and node.name == "Inst")
    assert instance.path == ("TreeUnit", "Inst")
    assert instance.definition_key is None
    assert instance.target_key == index.definitions_of("OuterType")[0].key
    assert instance.origin == "Lib/TreeUnit.s"
    assert index.definitions_of("Inst") == ()


def test_target_view_and_ordered_merge_view_keep_closure_separate() -> None:
    shared_right = _record_source(
        "Right",
        moduletypes=(
            "   SharedType = MODULEDEFINITION DateCode_ 1\n"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ENDDEF (*SharedType*);\n"
        ),
    )
    shared_left = _record_source(
        "Left",
        moduletypes=(
            "   SharedType = MODULEDEFINITION DateCode_ 2\n"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ENDDEF (*SharedType*);\n"
        ),
    )
    deep = _record_source(
        "Base",
        moduletypes=(
            "   DeepType = MODULEDEFINITION DateCode_ 1\n"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ENDDEF (*DeepType*);\n"
        ),
    )
    main = _record_source("Main")
    programs = {
        "Main": SattLineProgram(name="Main", code=parse_source_text(main), dependencies=("Left", "Right")),
        "Left": SattLineProgram(name="Left", code=parse_source_text(shared_left), dependencies=("Base",)),
        "Right": SattLineProgram(name="Right", code=parse_source_text(shared_right), dependencies=("Base",)),
        "Base": SattLineProgram(name="Base", code=parse_source_text(deep)),
    }
    index = SattLineProject.from_programs(programs).index
    view = index.target_view("Main")

    selected = view.lookup_moduletype("SharedType")
    assert selected is not None
    assert selected.datecode == 1
    assert view.lookup_moduletype("DeepType") is None
    assert view.lookup_moduletype("MissingType") is None

    merge = index.ordered_merge_view("Main")
    assert merge.owners == ("MAIN", "RIGHT", "LEFT")
    shared_entries = [
        entry
        for entry in merge.entries
        if entry.definition.kind is SymbolKind.MODULETYPE and entry.definition.name == "SharedType"
    ]
    assert [entry.owner for entry in shared_entries] == ["RIGHT", "LEFT"]
    assert shared_entries[0].selected is True
    assert shared_entries[1].selected is False
    assert shared_entries[1].shadowed_by == shared_entries[0].definition.key
    assert all(
        definition.name != "DeepType" for definition in merge.selected if definition.kind is SymbolKind.MODULETYPE
    )
    visible_keys = {definition.key for definition in view.visible_definitions}
    assert shared_entries[0].definition.key in visible_keys
    assert shared_entries[1].definition.key not in visible_keys

    assert "BASE" in index.loading_closure("Main")
    assert index.definitions_of("DeepType")[0].owner == "BASE"


def test_graphics_references_and_expression_calls_join_only_with_origin_and_span() -> None:
    expr = "Abs(Speed) > 0.0"
    graphics_text = f"Var meta 5 Speed\nExpr meta {len(expr)} {expr}\n"
    graphics = parse_graphics_text(graphics_text)
    source = _record_source(
        "GraphicsUnit",
        locals_="   Speed: real;\n",
    )
    source_path = Path("/x/Lib/GraphicsUnit.s")
    program = SattLineProgram(
        name="GraphicsUnit",
        code=parse_source_text(source),
        source_path=source_path,
        library="Lib",
        format=ProgramFormat(mode=LoadMode.DRAFT, graphics_ext=".g"),
        graphics=graphics,
    )
    index = SattLineProject.from_programs({"GraphicsUnit": program}).index
    speed = index.definitions_of("Speed")[0]
    graphics_refs = [ref for ref in index.references if ref.origin is ReferenceOrigin.GRAPHICS]
    assert len(graphics_refs) == 2
    assert all(ref.text == "Speed" for ref in graphics_refs)
    assert all(ref.source == "Lib/GraphicsUnit.g" for ref in graphics_refs)
    assert all(ref.target_key == speed.key for ref in graphics_refs)
    assert len({ref.span for ref in graphics_refs}) == 2
    graphics_calls = [call for call in index.calls if call.origin is ReferenceOrigin.GRAPHICS]
    assert len(graphics_calls) == 1
    assert graphics_calls[0].name == "Abs"
    assert graphics_calls[0].source == "Lib/GraphicsUnit.g"
    assert graphics_calls[0].target == "abs"
    assert graphics_calls[0].argument_facts[0].reference_key == speed.key

    no_origin = SattLineProgram(
        name="GraphicsUnit",
        code=parse_source_text(source),
        graphics=graphics,
    )
    no_origin_index = SattLineProject.from_programs({"GraphicsUnit": no_origin}).index
    assert not [ref for ref in no_origin_index.references if ref.origin is ReferenceOrigin.GRAPHICS]
    assert not [call for call in no_origin_index.calls if call.origin is ReferenceOrigin.GRAPHICS]


def test_unresolved_reasons_and_declaration_modifiers() -> None:
    source = _record_source(
        "Facts",
        records=("   Mode = RECORD DateCode_ 1\n      Active: boolean State := False;\n   ENDDEF (*Mode*);\n"),
        locals_=("   Data: Mode Const := Default;\n   Value: real;\n"),
        code=("      Value = MissingName + Ghost(1);\n      Value = Data.Nope;\n"),
    )
    program = SattLineProgram(name="Facts", code=parse_source_text(source))
    index = SattLineProject.from_programs({"Facts": program}).index

    field = index.definitions_of("Active")[0]
    assert field.kind is SymbolKind.FIELD
    assert field.modifiers == ("state",)
    assert field.initializer is False
    data = index.definitions_of("Data")[0]
    assert data.modifiers == ("const",)
    assert data.datatype == "Mode"

    missing = index.usages_of("MissingName")[0]
    assert missing.target_key is None
    assert missing.unresolved_reason is UnresolvedReason.NO_SELECTED_OWNER
    ghost = index.calls_by_name("Ghost")[0]
    assert ghost.call_kind is CallKind.UNKNOWN
    assert ghost.target is None
    assert ghost.signature is None
    assert ghost.unresolved_reason is UnresolvedReason.UNKNOWN_RULE
    unknown_field = index.usages_of("Data.Nope")[0]
    assert unknown_field.target_key is None
    assert unknown_field.unresolved_reason is UnresolvedReason.UNKNOWN_FIELD


def test_resolved_index_is_built_once_and_deterministic(tmp_path: Path) -> None:
    project = _library_project(tmp_path)
    first = project.index
    assert project.index is first
    assert first is project.index

    rebuilt = ProjectIndex(project.programs())
    assert tuple(definition.key for definition in rebuilt.definitions) == tuple(
        definition.key for definition in first.definitions
    )
    assert [(ref.text, ref.line, ref.column, ref.target_key, ref.unresolved_reason) for ref in rebuilt.references] == [
        (ref.text, ref.line, ref.column, ref.target_key, ref.unresolved_reason) for ref in first.references
    ]
    assert [(call.name, call.line, call.column, call.target) for call in rebuilt.calls] == [
        (call.name, call.line, call.column, call.target) for call in first.calls
    ]


def _private_context(
    program: SattLineProgram,
    *,
    unit_key: str,
    mapping_key: str,
) -> _UnitContext:
    root = _TreeRecord(
        kind=ModuleNodeKind.ROOT,
        name=program.name,
        path=(program.name,),
        owner=unit_key,
        origin=program.name,
        node_id=None,
        parent=None,
    )
    return _UnitContext(
        unit_key=unit_key,
        mapping_key=mapping_key,
        program=program,
        file=program.name,
        library=None,
        source=program.name,
        builder=ScopeBuilder(program.code),
        type_graph=TypeGraph.from_datatypes(program.code.datatype_defs),
        root=root,
    )


def test_properties_origin_fallback_modifiers_and_edge_queries(tmp_path: Path) -> None:
    project = _library_project(tmp_path)
    index = project.index

    count = index.definitions_of("Count")[0]
    count_ref = index.references_to(count.key)[0]
    assert count_ref.name == "Data.Inner.Count"
    assert count_ref.resolved is True
    assert index.usages_of("MissingName") == ()
    missing_index = SattLineProject.from_programs(
        {
            "MissingUnit": SattLineProgram(
                name="MissingUnit",
                code=parse_source_text(
                    _record_source(
                        "MissingUnit",
                        locals_="   Value: real;\n",
                        code="      Value = MissingName;\n",
                    )
                ),
            )
        }
    ).index
    missing_ref = missing_index.usages_of("MissingName")[0]
    assert missing_ref.name == "MissingName"
    assert missing_ref.resolved is False

    call = index.calls_by_name("abs")[0]
    assert call.selected_target == "abs"
    assert call.module_context == "Main"
    assert index.module_tree("Main").root.display_path == "Main"
    assert index.ordered_merge_view("Main").definitions

    assert count.span is not None
    assert count in index.definitions_at("./LibCore/Core.s", count.span.line, count.span.column)
    assert count in index.definitions_at("LibCore/Core.s", count.span.line)
    assert count_ref.span is not None
    assert count_ref in index.references_at("./App/Main.s", count_ref.span.line, count_ref.span.column)
    assert index.calls_by_file("./App/Main.s")
    assert index.definitions_at("NoSuch.s", 1) == ()
    assert index.references_at("NoSuch.s", 1) == ()
    assert index.calls_by_file("NoSuch.s") == ()

    view = index.target_view("Main")
    assert view.unit == "MAIN"
    assert view.unit_name == "Main"
    assert view.lookup_datatype("OuterRec") is not None
    assert view.lookup_datatype("MissingRec") is None
    assert view.lookup_datatype("OuterRec") is not None
    assert view.lookup_moduletype("CoreType") is not None
    assert view.lookup_moduletype("MissingType") is None
    assert view.datatypes
    assert view.moduletypes
    assert index.target_visible_definitions("Main")

    for method in (index.target_view, index.ordered_merge_view, index.loading_closure, index.module_tree):
        with pytest.raises(KeyError):
            method("MissingUnit")


def test_origin_fallback_modifiers_and_segment_fallback() -> None:
    origin_program = SattLineProgram(name="OriginUnit", code=parse_source_text(_record_source("OriginUnit")))
    origin_program.code.origin_file = "Origin.s"
    origin_index = SattLineProject.from_programs({"OriginUnit": origin_program}).index
    assert origin_index.definitions_of("OriginUnit")[0].file == "Origin.s"

    global_source = _record_source(
        "Globals",
        locals_="   GlobalVal: GLOBAL integer := 0;\n",
    )
    global_index = SattLineProject.from_programs(
        {"Globals": SattLineProgram(name="Globals", code=parse_source_text(global_source))}
    ).index
    assert "global" in global_index.definitions_of("GlobalVal")[0].modifiers

    duplicate_attribute = Variable(name="Dup", datatype="integer", const=True, attribute_order=("const", "const"))
    fallback_flag = Variable(name="Flag", datatype="integer", const=True, attribute_order=())
    synthetic_program = SattLineProgram(
        name="Modifiers",
        code=BasePicture(
            header=ModuleHeader(name="Modifiers"),
            localvariables=[duplicate_attribute, fallback_flag],
        ),
    )
    modifier_index = SattLineProject.from_programs({"Modifiers": synthetic_program}).index
    assert modifier_index.definitions_of("Dup")[0].modifiers == ("const",)
    assert modifier_index.definitions_of("Flag")[0].modifiers == ("const",)

    segments = index_module._variable_segments("A.B", (IdentifierSegment("", False),))
    assert [segment.spelling for segment in segments] == ["A", "B"]


def test_unit_key_duplicate_mapping_and_merge_closure_defensive_branches() -> None:
    other = SattLineProgram(name="Other", code=parse_source_text(_record_source("Other")))
    main_program = SattLineProgram(name="Main", code=parse_source_text(_record_source("Main")))
    upper_program = SattLineProgram(name="MAIN", code=parse_source_text(_record_source("MAIN")))
    index = ProjectIndex({"zz": other, "a": main_program, "b": upper_program})
    assert len({definition.owner for definition in index.definitions}) == 3
    assert index.module_tree("a").root.name == "Main"

    merge_main = SattLineProgram(name="Main", code=main_program.code, dependencies=("Other",))
    merge_index = ProjectIndex(
        {
            "Main": merge_main,
            "Other": other,
        }
    )
    merge_index._lookup_dependencies["Main"] = ("Other", "MissingKey")
    assert merge_index.ordered_merge_view("Main").owners == ("MAIN", "OTHER")
    merge_index._mapping_by_unit.pop("OTHER")
    assert merge_index.loading_closure("Other") == frozenset({"OTHER"})

    merge_index._source_aliases.clear()
    merge_index._source_aliases["ALIAS"] = "Canonical.s"
    assert merge_index.calls_by_file("canonical.s") == ()

    self_program = SattLineProgram(
        name="SelfDep",
        code=parse_source_text(_record_source("SelfDep")),
        dependencies=("SelfDep",),
    )
    self_index = SattLineProject.from_programs({"SelfDep": self_program}).index
    assert self_index.ordered_merge_view("SelfDep").owners == ("SELFDEP",)
    assert self_index.loading_closure("SelfDep") == frozenset({"SELFDEP"})

    first = SattLineProgram(name="First", code=parse_source_text(_record_source("First")), dependencies=("Second",))
    second = SattLineProgram(name="Second", code=parse_source_text(_record_source("Second")), dependencies=("First",))
    cycle_index = SattLineProject.from_programs({"First": first, "Second": second}).index
    assert cycle_index.loading_closure("First") == frozenset({"FIRST", "SECOND"})

    leaf = SattLineProgram(name="Leaf", code=parse_source_text(_record_source("Leaf")))
    mid = SattLineProgram(
        name="Mid",
        code=parse_source_text(_record_source("Mid")),
        dependencies=("Leaf",),
    )
    top = SattLineProgram(
        name="Top",
        code=parse_source_text(_record_source("Top")),
        dependencies=("Mid", "Leaf"),
    )
    diamond_index = SattLineProject.from_programs({"Top": top, "Mid": mid, "Leaf": leaf}).index
    assert diamond_index.loading_closure("Top") == frozenset({"TOP", "MID", "LEAF"})

    alpha = _record_source("Alpha", locals_="   VALUE: integer;\n")
    beta = _record_source("Beta", locals_="   Value: integer;\n")
    named_index = SattLineProject.from_programs(
        {
            "Alpha": SattLineProgram(name="Alpha", code=parse_source_text(alpha)),
            "Beta": SattLineProgram(name="Beta", code=parse_source_text(beta)),
        }
    ).index
    names = named_index.defined_names()
    assert "VALUE" in names or "Value" in names


def test_graphics_binding_path_row_and_origin_edge_branches() -> None:
    span_a = SourceSpan(start=0, end=1, line=1, column=1)
    span_b = SourceSpan(start=2, end=3, line=2, column=1)
    span_c = SourceSpan(start=4, end=5, line=3, column=1)
    graphics = GraphicsModel(
        bindings=(
            GraphicsBinding(kind="var", raw_text="Ignored", value=None, span=None),
            GraphicsBinding(kind="var", raw_text="   ", value=None, span=span_a),
            GraphicsBinding(kind="lit", raw_text="1", value=1, span=span_a),
            GraphicsBinding(kind="expr", raw_text="bad", value="not-an-expression", span=span_a),
            GraphicsBinding(kind="var", raw_text="Speed", value={"var_name": "Speed", "span": span_b}, span=span_b),
        ),
        picture_display_records=(
            GraphicsPictureDisplayRecord(
                record_index=0,
                start_line=1,
                end_line=4,
                path_rows=(
                    GraphicsPathRow(
                        record_index=0,
                        index_token="0",
                        index_value=0,
                        kind="literal",
                        raw_text="asset.bmp",
                        span=span_c,
                    ),
                    GraphicsPathRow(
                        record_index=0,
                        index_token="1",
                        index_value=1,
                        kind="variable",
                        raw_text="Speed",
                        span=span_b,
                    ),
                    GraphicsPathRow(
                        record_index=0,
                        index_token="2",
                        index_value=2,
                        kind="variable_invalid",
                        raw_text="Speed",
                        span=span_c,
                    ),
                ),
            ),
        ),
    )
    source_s = _record_source("GraphicsS", locals_="   Speed: real;\n")
    source_x = _record_source("GraphicsX", locals_="   Speed: real;\n")
    source_other = _record_source("GraphicsOther")
    project = SattLineProject.from_programs(
        {
            "GraphicsS": SattLineProgram(
                name="GraphicsS",
                code=parse_source_text(source_s),
                source_path=Path("/x/GraphicsS.s"),
                graphics=graphics,
            ),
            "GraphicsX": SattLineProgram(
                name="GraphicsX",
                code=parse_source_text(source_x),
                source_path=Path("/x/GraphicsX.x"),
                graphics=GraphicsModel(),
            ),
            "GraphicsOther": SattLineProgram(
                name="GraphicsOther",
                code=parse_source_text(source_other),
                source_path=Path("/x/GraphicsOther.txt"),
                graphics=GraphicsModel(),
            ),
        }
    )
    index = project.index
    graphics_refs = [reference for reference in index.references if reference.origin is ReferenceOrigin.GRAPHICS]
    assert graphics_refs
    assert all(reference.source == "GraphicsS.g" for reference in graphics_refs)
    assert index.module_tree("GraphicsX")
    assert index.module_tree("GraphicsOther")


def test_frame_sequence_definition_resolves_from_owning_module() -> None:
    source = (
        _header("FrameSeq")
        + "LOCALVARIABLES\n   Output: integer := 0;\n"
        + "SUBMODULES\n"
        + "   FrameA Invocation\n"
        + "      ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4\n"
        + "       ) : MODULEDEFINITION DateCode_ 2 (Frame_Module)\n"
        + "   LOCALVARIABLES\n"
        + "      StartCmd: boolean := False;\n"
        + "   ModuleDef\n"
        + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "   ModuleCode\n"
        + "      SEQUENCE FrameSeq (SeqControl) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0\n"
        + "         SEQINITSTEP Running\n"
        + "            ENTERCODE\n"
        + "               StartCmd = False;\n"
        + "         SEQTRANSITION TrStart WAIT_FOR StartCmd\n"
        + "      ENDSEQUENCE\n"
        + "   ENDDEF (*FrameA*);\n"
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "ModuleCode\n"
        + "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        + "      Output = Running;\n"
        + "ENDDEF (*BasePicture*);\n"
    )
    project = SattLineProject.from_programs(
        {"FrameSeq": SattLineProgram(name="FrameSeq", code=parse_source_text(source, log_failures=False))}
    )
    index = project.index
    generated = index.definitions_of("Running")
    assert len(generated) == 1
    assert generated[0].module_path == ("FrameSeq",)
    references = index.usages_of("Running")
    assert references
    assert references[0].target_key == generated[0].key
    assert references[0].unresolved_reason is None


def test_nested_typedefinitions_are_unit_declarations() -> None:
    source = (
        _header("NestedTypes")
        + "SUBMODULES\n"
        + "   Child Invocation\n"
        + "      ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4\n"
        + "       ) : MODULEDEFINITION DateCode_ 2\n"
        + "   TYPEDEFINITIONS\n"
        + "      LocalRec = RECORD DateCode_ 1\n"
        + "         Value: integer;\n"
        + "      ENDDEF (*LocalRec*);\n"
        + "   TYPEDEFINITIONS\n"
        + "      LocalType = MODULEDEFINITION DateCode_ 1\n"
        + "      MODULEPARAMETERS\n"
        + "         P: integer;\n"
        + "      ModuleDef\n"
        + "      ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "      ENDDEF (*LocalType*);\n"
        + "   LOCALVARIABLES\n"
        + "      Holder: LocalRec;\n"
        + "      Sink: integer;\n"
        + "   ModuleDef\n"
        + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "   ModuleCode\n"
        + "      EQUATIONBLOCK Work COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        + "         Sink = Holder.Value;\n"
        + "   ENDDEF (*Child*);\n"
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "ENDDEF (*BasePicture*);\n"
    )
    picture = parse_source_text(source, log_failures=False)
    project = SattLineProject.from_programs({"NestedTypes": SattLineProgram(name="NestedTypes", code=picture)})
    index = project.index
    assert index.definitions_of("LocalRec")
    assert index.definitions_of("LocalType")
    usages = index.usages_of("Holder.Value")
    assert usages
    assert usages[0].target_key is not None
    assert usages[0].unresolved_reason is None


def test_generated_sequences_and_duplicate_ast_nodes(tmp_path: Path) -> None:
    sequence_source = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: SeqUnit"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   StartCmd: boolean := False;
   Output: integer := 0;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   SEQUENCE MainSeq (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP Idle
         ENTERCODE
            Output = 0;
      SEQTRANSITION TrStart WAIT_FOR StartCmd AND Running.X
      SEQSTEP Running
         ACTIVECODE
            Output = Output + 1;
   ENDSEQUENCE
ENDDEF (*BasePicture*);
"""
    seq_index = SattLineProject.from_programs(
        {"SeqUnit": SattLineProgram(name="SeqUnit", code=parse_source_text(sequence_source))}
    ).index
    generated = [definition for definition in seq_index.definitions if definition.name == "Running"]
    assert len(generated) == 1
    assert generated[0].modifiers == ("generated",)
    field_ref = seq_index.usages_of("Running.X")[0]
    assert field_ref.unresolved_reason is None
    assert field_ref.target_key is not None
    field_definition = seq_index.definition(field_ref.target_key)
    assert field_definition is not None
    assert field_definition.kind is SymbolKind.FIELD
    assert field_definition.name == "X"
    assert field_definition.datatype == "boolean"
    assert field_definition in seq_index.definitions_of("X")
    assert field_definition in seq_index.definitions
    assert "X" in seq_index.defined_names(kind=SymbolKind.FIELD)

    record = DataType(name="Rec", description=None, datecode=1, var_list=[Variable("Field", "integer")])
    moduletype = ModuleTypeDef(name="MT", moduleparameters=[Variable("P", "real")])
    instance = ModuleTypeInstance(header=ModuleHeader(name="Inst"), moduletype_name="MT")
    child = SingleModule(header=ModuleHeader(name="Child"), localvariables=[])
    variable = Variable(name="V", datatype="integer")
    sequence_one = Sequence(name="Seq", type="SEQUENCE", code=[])
    sequence_two = Sequence(name="Seq", type="SEQUENCE", code=[])
    modulecode_one = ModuleCode(sequences=[sequence_one])
    modulecode_two = ModuleCode(sequences=[sequence_two])
    sections = [
        ModuleSection(kind="definitions", definitions_kind="record", declarations=[record, record]),
        ModuleSection(kind="definitions", definitions_kind="moduletype", declarations=[moduletype, moduletype]),
        ModuleSection(kind="localvariables", variables=[variable, variable]),
        ModuleSection(kind="submodules", submodules=[instance, instance, child, child]),
        ModuleSection(kind="modulecode", modulecode=modulecode_one),
        ModuleSection(kind="modulecode", modulecode=modulecode_two),
    ]
    duplicate_program = SattLineProgram(
        name="Duplicate",
        code=BasePicture(
            header=ModuleHeader(name="Duplicate"),
            datatype_defs=[record],
            moduletype_defs=[moduletype],
            localvariables=[variable],
            submodules=[instance, child],
            modulecode=modulecode_one,
            sections=sections,
        ),
    )
    duplicate_index = SattLineProject.from_programs({"Duplicate": duplicate_program}).index
    assert len(duplicate_index.definitions_of("Rec")) == 1
    assert len(duplicate_index.definitions_of("MT")) == 1
    assert len(duplicate_index.definitions_of("V")) == 1
    assert len(duplicate_index.definitions_of("Seq")) == 1


def test_private_and_unknown_type_references_and_scalar_field_errors() -> None:
    secret_source = _record_source(
        "Secret",
        moduletypes=(
            "   HiddenType = PRIVATE_ MODULEDEFINITION DateCode_ 1\n"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ENDDEF (*HiddenType*);\n"
        ),
    )
    main_source = _record_source(
        "Main",
        records="   Mode = RECORD DateCode_ 1\n      Active: boolean;\n   ENDDEF (*Mode*);\n",
        locals_=("   Bad: MissingRec;\n   SpeedRef: real;\n   Data: Mode;\n"),
        submodules=(
            "   Missing Invocation\n"
            "      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5\n"
            "       ) : MissingType;\n"
            "   HiddenInst Invocation\n"
            "      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5\n"
            "       ) : HiddenType;\n"
        ),
        code=("      SpeedRef = SpeedRef.Nope;\n      SpeedRef = Bad.Field;\n      SpeedRef = Data.Nope;\n"),
    )
    project = SattLineProject.from_programs(
        {
            "Secret": SattLineProgram(name="Secret", code=parse_source_text(secret_source)),
            "Main": SattLineProgram(
                name="Main",
                code=parse_source_text(main_source),
                dependencies=("Secret",),
            ),
        }
    )
    index = project.index
    assert index.usages_of("MissingType")[0].unresolved_reason is UnresolvedReason.NO_SELECTED_OWNER
    assert index.usages_of("HiddenType")[0].unresolved_reason is UnresolvedReason.PRIVATE_DEFINITION
    assert index.usages_of("MissingRec")[0].unresolved_reason is UnresolvedReason.NO_SELECTED_OWNER
    assert index.usages_of("SpeedRef.Nope")[0].unresolved_reason is UnresolvedReason.UNKNOWN_FIELD
    assert index.usages_of("Bad.Field")[0].unresolved_reason is UnresolvedReason.UNKNOWN_DATATYPE


def test_global_mapping_sources_and_call_argument_forms(tmp_path: Path) -> None:
    global_source = _record_source(
        "GlobalCaller",
        moduletypes=(
            "   ChildType = MODULEDEFINITION DateCode_ 1\n"
            "   MODULEPARAMETERS\n"
            "      Setpoint: real;\n"
            "      Gain: real;\n"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ENDDEF (*ChildType*);\n"
        ),
        locals_="   GlobalSetpoint: real := 1.0;\n",
        submodules=(
            "   Child Invocation\n"
            "      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5\n"
            "       ) : ChildType (\n"
            "      Setpoint => GLOBAL GlobalSetpoint,\n"
            "      Gain => GLOBAL MissingGlobal);\n"
        ),
    )
    global_index = SattLineProject.from_programs(
        {"GlobalCaller": SattLineProgram(name="GlobalCaller", code=parse_source_text(global_source))}
    ).index
    global_target = global_index.definitions_of("GlobalSetpoint")[0]
    global_ref = global_index.usages_of("GlobalSetpoint")[0]
    assert global_ref.target_key == global_target.key
    assert global_index.usages_of("MissingGlobal")[0].unresolved_reason is UnresolvedReason.NO_SELECTED_OWNER

    root_var = Variable(name="Global", datatype="real")
    root_scope = Scope(
        owner="GlobalCaller",
        module_path=("GlobalCaller",),
        kind=ScopeKind.BASE_PICTURE,
        declarations={"GLOBAL": root_var},
    )
    frame_scope = Scope(
        parent=root_scope,
        owner="GlobalCaller",
        module_path=("GlobalCaller", "Frame"),
        kind=ScopeKind.FRAME,
        declarations={},
    )
    assert ProjectIndex._lookup_global(frame_scope, IdentifierSegment("Global")) == (root_scope, root_var)
    assert ProjectIndex._lookup_global(frame_scope, IdentifierSegment("Missing")) is None

    call_source = _record_source(
        "CallForms",
        locals_="   Value: real;\n   X: real;\n",
        code=('      Value = Abs(X + 1.0);\n      Value = Abs("text");\n'),
    )
    call_index = SattLineProject.from_programs(
        {"CallForms": SattLineProgram(name="CallForms", code=parse_source_text(call_source))}
    ).index
    calls = call_index.calls_by_name("Abs")
    assert any(argument.kind is ArgumentKind.EXPRESSION for call in calls for argument in call.argument_facts)
    assert any(argument.kind is ArgumentKind.LITERAL for call in calls for argument in call.argument_facts)
    assert index_module._expression_span(object()) is None


def test_private_helper_branches_cover_context_scope_and_tree_edges() -> None:
    source = _record_source(
        "Facts",
        records=(
            "   Inner = RECORD DateCode_ 1\n"
            "      Count: integer;\n"
            "   ENDDEF (*Inner*);\n"
            "   Outer = RECORD DateCode_ 2\n"
            "      Inner: Inner;\n"
            "   ENDDEF (*Outer*);\n"
        ),
        moduletypes=(
            "   MT = MODULEDEFINITION DateCode_ 1\n"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ENDDEF (*MT*);\n"
        ),
        locals_="   Data: Outer;\n",
    )
    program = SattLineProgram(name="Facts", code=parse_source_text(source))
    index = ProjectIndex({"Facts": program})
    ctx = _private_context(program, unit_key="FACTS", mapping_key="Facts")

    assert index._nearest_record(ctx, ()) is ctx.root
    assert index._sequence_owner_record(ctx, ()) is ctx.root
    assert index._sequence_owner_record(ctx, (SingleModule(header=ModuleHeader(name="Unbuilt")),)) is ctx.root
    index._record_scope(ctx, object(), ())
    varref = VarRef(name="Data")
    index._handle_varref(ctx, varref, ())
    assert ctx.raw_references
    ctx.raw_references.clear()

    mapping_target = VarRef(name="P")
    mapping = ParameterMapping(
        target=mapping_target,
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=varref,
    )
    single = SingleModule(header=ModuleHeader(name="Unbuilt"))
    scope, path, global_scope = index._context_for_reference(ctx, varref, (mapping, single))
    assert scope is ctx.builder.build()
    assert path == ctx.root.path
    assert global_scope is None

    empty_scope = Scope(
        owner="Facts",
        module_path=("Facts",),
        kind=ScopeKind.BASE_PICTURE,
        declarations={"MISSING": Variable(name="MISSING", datatype="integer")},
    )
    assert index._variable_definition_key(ctx, empty_scope, Variable(name="Unknown", datatype="integer")) is None
    assert index._resolve_variable_reference(ctx, None, None) == (
        None,
        UnresolvedReason.NO_SELECTED_OWNER,
    )
    assert index._resolve_variable_reference(ctx, VarRef(name="X"), None) == (
        None,
        UnresolvedReason.NO_SELECTED_OWNER,
    )
    empty_ref = VarRef(name="", segments=())
    assert index._resolve_variable_reference(ctx, empty_ref, empty_scope) == (
        None,
        UnresolvedReason.NO_SELECTED_OWNER,
    )
    assert index._resolve_variable_reference(ctx, VarRef(name="MISSING"), empty_scope) == (
        None,
        UnresolvedReason.NO_SELECTED_OWNER,
    )

    field_result = index._resolve_field_chain(
        ctx,
        "ghost",
        Variable(name="Data", datatype="Outer"),
        (IdentifierSegment("Inner"), IdentifierSegment("Count")),
    )
    assert field_result == (None, UnresolvedReason.UNKNOWN_FIELD)
    count_definition = index.definitions_of("Count")[0]
    outer_type = next(item for item in program.code.datatype_defs if item.name == "Outer")
    inner_type = next(item for item in program.code.datatype_defs if item.name == "Inner")
    outer_inner = outer_type.var_list[0]
    inner_count = inner_type.var_list[0]
    index._definitions_by_node_id[id(outer_inner)] = "ghost"
    index._definitions_by_node_id[id(inner_count)] = count_definition.key
    assert index._resolve_field_chain(
        ctx,
        "ghost",
        Variable(name="Data", datatype="Outer"),
        (IdentifierSegment("Inner"), IdentifierSegment("Count")),
    ) == (count_definition.key, None)
    index._definitions_by_node_id.clear()

    assert index._expression_datatype(ctx, VarRef(name="X"), None) is None
    assert index._resolve_datatype_reference(ctx, "Inner") == (None, UnresolvedReason.NO_SELECTED_OWNER)
    assert index._resolve_moduletype_reference(ctx, "MT") == (None, UnresolvedReason.NO_SELECTED_OWNER)

    root = _TreeRecord(
        kind=ModuleNodeKind.ROOT,
        name="Facts",
        path=("Facts",),
        owner="FACTS",
        origin="Facts",
        node_id=None,
        parent=None,
    )
    shared = _TreeRecord(
        kind=ModuleNodeKind.DEFINITION,
        name="Shared",
        path=("Facts", "Shared"),
        owner="FACTS",
        origin="Facts",
        node_id=None,
        parent=root,
    )
    root.children.extend([shared, shared])
    ctx.root = root
    tree = index._finalize_tree(ctx)
    assert sum(1 for node in tree if node.name == "Shared") == 2

    definition = index._define(
        ctx,
        namespace=DefinitionNamespace.VARIABLE,
        kind=SymbolKind.VARIABLE,
        name="Synthetic",
        module_path=("Facts",),
        field_path=(),
        display_path="Facts.Synthetic",
        span=None,
        datatype="integer",
        initializer=None,
        modifiers=(),
        node_id=None,
        location_name=None,
    )
    assert definition.name == "Synthetic"


def test_private_datatype_selection_private_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    source = _record_source("PrivateField", locals_="   Data: MissingRec;\n")
    program = SattLineProgram(name="PrivateField", code=parse_source_text(source))
    index = ProjectIndex({"PrivateField": program})
    ctx = _private_context(program, unit_key="PRIVATEFIELD", mapping_key="PrivateField")

    def fake_select(
        requester: str,
        name: str,
        namespace: DefinitionNamespace | str | None = None,
    ) -> DefinitionSelection[DataType]:
        del requester, name, namespace
        return DefinitionSelection[DataType](SelectionStatus.PRIVATE)

    monkeypatch.setattr(index._datatype_resolver, "select", fake_select)
    result = index._resolve_field_chain(
        ctx,
        "ghost",
        Variable(name="Data", datatype="MissingRec"),
        (IdentifierSegment("Field"),),
    )
    assert result == (None, UnresolvedReason.PRIVATE_DEFINITION)

    def fake_found_without_definition(
        requester: str,
        name: str,
        namespace: DefinitionNamespace | str | None = None,
    ) -> DefinitionSelection[DataType]:
        del requester, name, namespace
        return DefinitionSelection[DataType](SelectionStatus.FOUND)

    monkeypatch.setattr(index._datatype_resolver, "select", fake_found_without_definition)
    assert index._resolve_field_chain(
        ctx,
        "ghost",
        Variable(name="Data", datatype="MissingRec"),
        (IdentifierSegment("Field"),),
    ) == (None, UnresolvedReason.UNKNOWN_DATATYPE)
