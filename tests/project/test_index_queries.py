"""Indexed and query-scoped resolved project index queries."""

from __future__ import annotations

from pathlib import Path

import pytest

from sattline_parser import parse_source_text
from sattline_parser.names import fold_identifier
from sattline_parser.project import (
    AccessMode,
    AccessRole,
    CallKind,
    IndexFamily,
    ReferenceOrigin,
    ResolvedDefinition,
    SattLineProgram,
    SattLineProject,
    SymbolKind,
    UnresolvedReason,
    parse_graphics_text,
)
from tests._typing_support import invalid_value


def _source(
    name: str,
    *,
    typedefs: str = "",
    moduletypes: str = "",
    locals_: str = "",
    submodules: str = "",
    code: str = "",
) -> str:
    header = (
        '"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        f'"Program date: 2026-06-19-12:00:00.000, name: {name}"\n\n'
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n\n"
    )
    definitions = (f"TYPEDEFINITIONS\n{typedefs}" if typedefs else "") + (
        f"TYPEDEFINITIONS\n{moduletypes}" if moduletypes else ""
    )
    local_block = f"LOCALVARIABLES\n{locals_}" if locals_ else ""
    submodule_block = f"SUBMODULES\n{submodules}" if submodules else ""
    module_code = f"ModuleCode\n   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n{code}" if code else ""
    footer = f"ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n{module_code}ENDDEF (*BasePicture*);\n"
    return header + definitions + local_block + submodule_block + footer


def _record_source(field_name: str, field_type: str = "integer") -> str:
    return (
        "   SharedRec = RECORD DateCode_ 1\n"
        "      Count: integer;\n"
        f"      {field_name}: {field_type};\n"
        "   ENDDEF (*SharedRec*);\n"
    )


def _moduletype_source(type_name: str) -> str:
    return (
        f"   {type_name} = MODULEDEFINITION DateCode_ 1\n"
        "   MODULEPARAMETERS\n"
        "      P: integer;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        f"   ENDDEF (*{type_name}*);\n"
    )


def _instance(label: str, type_name: str, mappings: str = "") -> str:
    tail = f" ( {mappings} );" if mappings else ";"
    return f"   {label} Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : {type_name}{tail}"


def _project() -> SattLineProject:
    lib_a = _source(
        "LibA",
        typedefs=_record_source("value"),
        moduletypes=_moduletype_source("SharedType"),
        locals_="   SharedName: integer := 0;\n   LocalA: integer := 0;\n",
        code="      SharedName = abs(LocalA);\n",
    )
    lib_b = _source(
        "LibB",
        typedefs=_record_source("Value"),
        moduletypes=_moduletype_source("SharedType"),
        locals_="   SharedName: integer := 0;\n   LocalB: integer := 0;\n",
        code="      SharedName = Abs(LocalB);\n",
    )
    main = _source(
        "Main",
        locals_=("   Data: SharedRec;\n   Output: integer := 0;\n   SharedName: integer := 0;\n"),
        submodules=_instance("Child", "SharedType", "P => Output"),
        code=(
            "      Output = Data.Count;\n"
            "      Output = MissingName + Ghost(1);\n"
            "      Output = Data.Nope;\n"
            "      Output = Abs(Output) + Abs(Output);\n"
            "      SharedName = Abs(Output);\n"
        ),
    )
    user = _source(
        "User",
        locals_="   Data: SharedRec;\n   Output: integer := 0;\n",
        code="      Output = Data.Count;\n      Output = Abs(Output);\n",
    )
    other = _source(
        "Other",
        locals_="   SharedName: integer := 0;\n",
        code="      SharedName = Abs(SharedName);\n",
    )
    return SattLineProject.from_programs(
        {
            "LibA": SattLineProgram(name="LibA", code=parse_source_text(lib_a, log_failures=False)),
            "LibB": SattLineProgram(name="LibB", code=parse_source_text(lib_b, log_failures=False)),
            "Main": SattLineProgram(
                name="Main",
                code=parse_source_text(main, log_failures=False),
                dependencies=("LibA", "LibB"),
            ),
            "User": SattLineProgram(
                name="User",
                code=parse_source_text(user, log_failures=False),
                dependencies=("LibB",),
            ),
            "Other": SattLineProgram(name="Other", code=parse_source_text(other, log_failures=False)),
        }
    )


def _expected_defined_names(
    definitions: tuple[ResolvedDefinition, ...],
    kind: SymbolKind | None,
) -> tuple[str, ...]:
    spellings: dict[str, str] = {}
    for definition in definitions:
        if kind is not None and definition.kind is not kind:
            continue
        key = fold_identifier(definition.name)
        current = spellings.get(key)
        if current is None or definition.name < current:
            spellings[key] = definition.name
    return tuple(spellings[key] for key in sorted(spellings))


def _transitive_record_project() -> SattLineProject:
    core = _source(
        "Core",
        typedefs=("   InnerRec = RECORD DateCode_ 1\n      Count: integer := 1;\n   ENDDEF (*InnerRec*);\n"),
    )
    mid = _source(
        "Mid",
        typedefs=("   MidRec = RECORD DateCode_ 1\n      Inner: InnerRec;\n   ENDDEF (*MidRec*);\n"),
    )
    app = _source(
        "App",
        locals_="   Data: MidRec;\n   Output: integer := 0;\n",
        code="      Output = Data.Inner.Count;\n",
    )
    return SattLineProject.from_programs(
        {
            "Core": SattLineProgram(name="Core", code=parse_source_text(core, log_failures=False)),
            "Mid": SattLineProgram(
                name="Mid",
                code=parse_source_text(mid, log_failures=False),
                dependencies=("Core",),
            ),
            "App": SattLineProgram(
                name="App",
                code=parse_source_text(app, log_failures=False),
                dependencies=("Mid",),
            ),
        }
    )


def test_transitive_field_owner_candidates_match_full_build() -> None:
    full = _transitive_record_project().index
    full_references = full.references
    full_accesses = full.accesses
    count = full.definitions_of("Count", kind=SymbolKind.FIELD, unit="Core")[0]
    app_reference = next(reference for reference in full.references_for("App") if reference.text == "Data.Inner.Count")
    assert app_reference.target_key == count.key

    expected_references = tuple(reference for reference in full_references if reference.target_key == count.key)
    assert expected_references
    expected_accesses = tuple(access for access in full_accesses if access.target_key == count.key)
    expected_writes = tuple(
        access for access in expected_accesses if access.mode in {AccessMode.WRITE, AccessMode.READ_WRITE}
    )
    expected_reads = tuple(
        access for access in expected_accesses if access.mode in {AccessMode.READ, AccessMode.READ_WRITE}
    )

    scoped = _transitive_record_project().index
    assert scoped.references_to(count.key) == expected_references
    assert scoped.accesses_to(count.key) == expected_accesses
    assert scoped.writes_for(count.key) == expected_writes
    assert scoped.reads_for(count.key) == expected_reads
    assert scoped._references_built is False
    assert scoped._accesses_built is False
    assert "APP" in scoped._contexts


def test_unit_location_index_returns_empty_for_unknown_source() -> None:
    index = _project().index
    assert index.definitions_at("LibA", 1, unit="Main") == ()
    assert index.references_at("LibA", 1, unit="Main") == ()
    assert index.accesses_at("LibA", 1, unit="Main") == ()


def test_definitions_by_suffix_index_language_fold_and_limits() -> None:
    index = _project().index

    count_definitions = index.definitions_by_suffix("Count", kind=SymbolKind.FIELD)
    assert count_definitions
    assert index.definitions_by_suffix("count", kind=SymbolKind.FIELD) is count_definitions
    assert index.definitions_by_suffix("Count", kind=SymbolKind.FIELD, limit=1) == count_definitions[:1]
    assert index.definitions_by_suffix("Count", kind=SymbolKind.FIELD, limit=99) == count_definitions
    assert index.definitions_by_suffix("sharedrec") == index.definitions_by_suffix("SHAREDREC")
    assert index.definitions_by_suffix("", kind=SymbolKind.DATATYPE)
    assert index.definitions_by_suffix("NoSuchSuffix") == ()
    assert index.definitions_by_suffix("a")
    filtered_suffix = index.definitions_by_suffix("e", kind=SymbolKind.FIELD)
    assert filtered_suffix
    assert all(definition.kind is SymbolKind.FIELD for definition in filtered_suffix)

    unit_count = index.definitions_by_suffix("Count", kind=SymbolKind.FIELD, unit="LibB")
    assert {definition.owner for definition in unit_count} == {"LIBB"}
    assert index.definitions_by_suffix("COUNT", kind=SymbolKind.FIELD, unit="LibB", limit=1) == unit_count[:1]


def test_definition_and_reference_location_indexes_preserve_multiplicity() -> None:
    index = _project().index

    output = index.definitions_of("Output", kind=SymbolKind.VARIABLE, unit="Main")[0]
    assert output.span is not None
    assert index.definitions_at("Main", output.span.line, output.span.column, unit="Main") == (output,)
    assert index.definitions_at(output.source, output.span.line, output.span.column) == (output,)
    assert index.definitions_at("Main", output.span.line, limit=1, unit="Main") == (output,)
    assert index.definitions_at("Main", output.span.line, -1, unit="Main") == ()
    assert index.definitions_at("Main", 1, unit="Main") == ()
    assert index.definitions_at("Main", 100000, unit="Main") == ()
    assert index.definitions_at("Missing.s", 1) == ()

    main_references = index.references_for("Main")
    line_counts: dict[int, int] = {}
    for reference in main_references:
        if reference.span is not None:
            line_counts[reference.line] = line_counts.get(reference.line, 0) + 1
    reference_line = next(line for line, count in sorted(line_counts.items()) if count >= 2)
    expected_references = tuple(
        reference for reference in main_references if reference.span is not None and reference.line == reference_line
    )
    assert len(expected_references) >= 2
    assert index.references_at("Main", reference_line, unit="Main") == expected_references
    assert index.references_at("Main", reference_line, limit=1, unit="Main") == expected_references[:1]
    assert index.references_at("Main", reference_line, limit=1) == expected_references[:1]
    first_reference = expected_references[0]
    assert first_reference.span is not None
    assert first_reference in index.references_at(
        "Main",
        reference_line,
        first_reference.span.column,
        unit="Main",
    )
    assert index.references_at("Main", reference_line, 100000, unit="Main") == ()
    assert index.references_at("Main", 100000, unit="Main") == ()
    assert index.references_at("Main", 1, unit="Main") == ()
    assert index.references_at("Missing.s", 1) == ()


def test_access_location_indexes_preserve_multiplicity() -> None:
    index = _project().index
    main_accesses = index.accesses_for("Main")
    line_counts: dict[int, int] = {}
    for access in main_accesses:
        if access.span is not None:
            line_counts[access.line] = line_counts.get(access.line, 0) + 1
    access_line = next(line for line, count in sorted(line_counts.items()) if count >= 2)
    expected_accesses = tuple(
        access for access in main_accesses if access.span is not None and access.line == access_line
    )
    assert expected_accesses
    assert index.accesses_at("Main", access_line, unit="Main") == expected_accesses
    assert index.accesses_at("Main", access_line, limit=1, unit="Main") == expected_accesses[:1]
    assert index.accesses_at("Main", access_line, limit=1) == expected_accesses[:1]
    first_access = expected_accesses[0]
    assert first_access.span is not None
    assert first_access in index.accesses_at(
        "Main",
        access_line,
        first_access.span.column,
        unit="Main",
    )
    assert index.accesses_at("Main", access_line, 100000, unit="Main") == ()
    assert index.accesses_at("Main", 100000, unit="Main") == ()
    assert index.accesses_at("Main", 1, unit="Main") == ()
    assert index.accesses_at("Missing.s", 1) == ()


def test_definition_queries_match_full_build() -> None:
    full = _project().index
    full_definitions = full.definitions
    lib_b_count = full.definitions_of("Count", kind=SymbolKind.FIELD, unit="LibB")[0]
    lib_a_count = full.definitions_of("Count", kind=SymbolKind.FIELD, unit="LibA")[0]
    assert lib_b_count.key != lib_a_count.key

    scoped = _project().index
    assert scoped.definitions_of("Count", kind=SymbolKind.FIELD) == tuple(
        definition
        for definition in full_definitions
        if fold_identifier(definition.name) == fold_identifier("Count") and definition.kind is SymbolKind.FIELD
    )
    assert scoped.definitions_of("Count", kind=SymbolKind.FIELD, unit="LibB") == (lib_b_count,)
    assert scoped.definition(lib_b_count.key, unit="LibB") == lib_b_count
    assert scoped.definition(lib_a_count.key, unit="LibB") is None
    assert scoped.definition("missing-key", unit="LibB") is None

    expected_suffix = tuple(
        definition
        for definition in full_definitions
        if fold_identifier(definition.name).endswith(fold_identifier("Count"))
        or fold_identifier(definition.display_path).endswith(fold_identifier("Count"))
    )
    assert scoped.definitions_by_suffix("COUNT") == expected_suffix
    assert scoped.definitions_by_suffix("COUNT", limit=2) == expected_suffix[:2]
    assert scoped.definitions_by_suffix("COUNT", unit="LibB") == (
        tuple(definition for definition in expected_suffix if definition.owner == "LIBB")
    )
    expected_names = _expected_defined_names(full_definitions, SymbolKind.VARIABLE)
    assert scoped.defined_names(kind=SymbolKind.VARIABLE) == expected_names
    assert scoped.defined_names(kind=SymbolKind.VARIABLE, limit=1) == expected_names[:1]
    main_definitions = tuple(definition for definition in full_definitions if definition.owner == "MAIN")
    assert scoped.defined_names(kind=SymbolKind.VARIABLE, unit="Main") == _expected_defined_names(
        main_definitions,
        SymbolKind.VARIABLE,
    )


def test_reference_and_call_queries_match_full_build() -> None:
    full = _project().index
    full_references = full.references
    full_calls = full.calls
    lib_b_count = full.definitions_of("Count", kind=SymbolKind.FIELD, unit="LibB")[0]
    scoped = _project().index

    expected_count_references = tuple(
        reference for reference in full_references if reference.target_key == lib_b_count.key
    )
    assert scoped.references_to(lib_b_count.key) == expected_count_references
    assert scoped.references_to(lib_b_count.key, limit=1) == expected_count_references[:1]
    assert scoped.references_to(lib_b_count.key, unit="Main") == tuple(
        reference for reference in expected_count_references if reference.owner == "MAIN"
    )
    assert scoped.references_to("missing-key") == ()

    expected_shared_refs = tuple(
        reference for reference in full_references if fold_identifier(reference.text) == fold_identifier("SharedName")
    )
    assert scoped.usages_of("sharedname") == expected_shared_refs
    assert scoped.usages_of("sharedname", limit=1) == expected_shared_refs[:1]
    assert scoped.usages_of("sharedname", kind=SymbolKind.VARIABLE, unit="Main") == tuple(
        reference
        for reference in expected_shared_refs
        if reference.owner == "MAIN" and reference.kind is SymbolKind.VARIABLE
    )

    expected_abs_calls = tuple(call for call in full_calls if fold_identifier(call.name) == fold_identifier("Abs"))
    assert scoped.calls_by_name("ABS") == expected_abs_calls
    assert scoped.calls_by_name("ABS", limit=1) == expected_abs_calls[:1]
    assert scoped.calls_by_name("ABS", unit="Main") == tuple(
        call for call in expected_abs_calls if call.owner == "MAIN"
    )
    assert scoped.calls_by_name("NoSuchCall") == ()
    main_calls = tuple(call for call in full_calls if call.owner == "MAIN")
    assert scoped.calls_by_file("Main") == main_calls
    assert scoped.calls_by_file("Main", limit=1) == main_calls[:1]
    assert scoped.calls_by_file("Main", unit="Main") == main_calls
    assert scoped.calls_by_file("Missing.s") == ()
    assert scoped.calls_by_file("Missing.s", unit="Main") == ()


def test_access_queries_match_full_build() -> None:
    full = _project().index
    full_accesses = full.accesses
    output = full.definitions_of("Output", kind=SymbolKind.VARIABLE, unit="Main")[0]
    scoped = _project().index

    expected_output_accesses = tuple(access for access in full_accesses if access.target_key == output.key)
    assert scoped.accesses_to(output.key) == expected_output_accesses
    assert scoped.accesses_to(output.key, limit=1) == expected_output_accesses[:1]
    assert scoped.accesses_to(output.key, unit="Main") == tuple(
        access for access in expected_output_accesses if access.owner == "MAIN"
    )
    assert scoped.accesses_to("missing-key") == ()

    expected_role_accesses = tuple(access for access in full_accesses if access.role is AccessRole.WRITE)
    assert scoped.accesses_by_role(AccessRole.WRITE, unit="Main") == tuple(
        access for access in expected_role_accesses if access.owner == "MAIN"
    )
    assert scoped.accesses_by_role("write") == expected_role_accesses
    assert scoped.accesses_by_role("write", limit=1) == expected_role_accesses[:1]

    expected_main_accesses = tuple(access for access in full_accesses if access.owner == "MAIN")
    assert scoped.accesses_by_file("Main") == expected_main_accesses
    assert scoped.accesses_by_file("Main", unit="Main") == expected_main_accesses
    assert scoped.accesses_by_file("Main", limit=1) == expected_main_accesses[:1]
    assert scoped.accesses_by_file("Missing.s") == ()
    assert scoped.accesses_by_file("Missing.s", unit="Main") == ()

    expected_output_writes = tuple(
        access
        for access in full_accesses
        if access.target_key == output.key and access.mode in {AccessMode.WRITE, AccessMode.READ_WRITE}
    )
    expected_output_reads = tuple(
        access
        for access in full_accesses
        if access.target_key == output.key and access.mode in {AccessMode.READ, AccessMode.READ_WRITE}
    )
    assert scoped.writes_for(output.key) == expected_output_writes
    assert scoped.writes_for(output.key, unit="Main") == tuple(
        access for access in expected_output_writes if access.owner == "MAIN"
    )
    assert scoped.writes_for(output.key, limit=1) == expected_output_writes[:1]
    assert scoped.reads_for(output.key) == expected_output_reads
    assert scoped.reads_for(output.key, unit="Main") == tuple(
        access for access in expected_output_reads if access.owner == "MAIN"
    )
    assert scoped.reads_for(output.key, limit=1) == expected_output_reads[:1]


def test_unit_scoped_queries_stay_lazy_until_ensure_family() -> None:
    keys = _project().index
    lib_b_count = keys.definitions_of("Count", kind=SymbolKind.FIELD, unit="LibB")[0]
    output = keys.definitions_of("Output", kind=SymbolKind.VARIABLE, unit="Main")[0]

    index = _project().index
    index.ensure_family(IndexFamily.DEFINITIONS, unit="Main")
    assert index._definitions_built is False
    assert index.definitions_of("Output", kind=SymbolKind.VARIABLE, unit="Main") == (output,)

    index.ensure_family(IndexFamily.REFERENCES, unit="Main")
    assert index._references_built is False
    assert index.references_to(lib_b_count.key, unit="Main")
    assert index.usages_of("SharedName", unit="Main")
    first_reference = next(reference for reference in index.references_for("Main") if reference.span is not None)
    assert first_reference.span is not None
    assert index.references_at(
        "Main",
        first_reference.span.line,
        first_reference.span.column,
        unit="Main",
    )

    index.ensure_family(IndexFamily.CALLS, unit="Main")
    assert index._calls_built is False
    assert index.calls_by_name("Abs", unit="Main")
    assert index.calls_by_file("Main", unit="Main")

    index.ensure_family(IndexFamily.ACCESSES, unit="Main")
    assert index._accesses_built is False
    assert index.accesses_to(output.key, unit="Main")
    assert index.accesses_by_role(AccessRole.WRITE, unit="Main")
    assert index.accesses_by_file("Main", unit="Main")
    first_access = next(access for access in index.accesses_for("Main") if access.span is not None)
    assert first_access.span is not None
    assert index.accesses_at(
        "Main",
        first_access.span.line,
        first_access.span.column,
        unit="Main",
    )
    assert index.writes_for(output.key, unit="Main")
    assert index.reads_for(output.key, unit="Main")
    assert index.definitions_by_suffix("put", unit="Main")
    assert index.defined_names(unit="Main")
    assert index.definition(output.key, unit="Main") == output

    assert index._definitions_built is False
    assert index._references_built is False
    assert index._calls_built is False
    assert index._accesses_built is False
    assert index._module_trees_built is False
    assert index._full_storage_expansion is None
    assert "LIBA" not in index._contexts
    assert "OTHER" not in index._contexts


def test_references_to_candidates_share_one_query_and_handle_builtin_and_unknown_owners() -> None:
    keys = _project().index
    lib_b_count = keys.definitions_of("Count", kind=SymbolKind.FIELD, unit="LibB")[0]
    lib_a_count = keys.definitions_of("Count", kind=SymbolKind.FIELD, unit="LibA")[0]

    index = _project().index
    references = index.references_to(lib_b_count.key)
    assert {reference.owner for reference in references} == {"MAIN", "USER"}
    assert index._definitions_built is False
    assert index._references_built is False
    assert set(index._contexts) == {"LIBB", "MAIN", "USER"}
    assert "LIBA" not in index._contexts
    assert "OTHER" not in index._contexts

    contexts = set(index._contexts)
    assert index.references_to(lib_b_count.key) == references
    assert set(index._contexts) == contexts
    assert index.references_to(lib_a_count.key) == ()
    assert index.references_to("no-separator") == ()
    assert index.references_to("MISSING|moduletype:missing||0") == ()
    assert index.references_to("<builtin>|field|field:missing||0") == ()
    assert index._references_built is False


def test_repeated_names_fold_collisions_unresolved_and_ordered_winners() -> None:
    index = _project().index

    lib_a_count = index.definitions_of("Count", kind=SymbolKind.FIELD, unit="LibA")[0]
    lib_b_count = index.definitions_of("Count", kind=SymbolKind.FIELD, unit="LibB")[0]
    lib_a_type = index.definitions_of("SharedType", kind=SymbolKind.MODULETYPE, unit="LibA")[0]
    lib_b_type = index.definitions_of("SharedType", kind=SymbolKind.MODULETYPE, unit="LibB")[0]

    shared_names = index.definitions_of("SHAREDNAME", kind=SymbolKind.VARIABLE)
    assert {definition.owner for definition in shared_names} == {"LIBA", "LIBB", "MAIN", "OTHER"}
    fields = index.definitions_of("value", kind=SymbolKind.FIELD)
    assert {(definition.owner, definition.name) for definition in fields} == {
        ("LIBA", "value"),
        ("LIBB", "Value"),
    }
    assert index.definitions_of("VALUE", kind=SymbolKind.FIELD, unit="LibA") == (
        next(definition for definition in fields if definition.owner == "LIBA"),
    )

    main_references = index.references_for("Main")
    data_count = next(reference for reference in main_references if reference.text == "Data.Count")
    assert data_count.target_key == lib_b_count.key
    assert data_count.target_key != lib_a_count.key
    assert index.references_to(lib_a_count.key) == ()
    shared_type_references = index.references_to(lib_b_type.key)
    assert {reference.owner for reference in shared_type_references} == {"MAIN"}
    assert index.references_to(lib_a_type.key) == ()

    lib_b_count_references = index.references_to(lib_b_count.key)
    assert {reference.owner for reference in lib_b_count_references} == {"MAIN", "USER"}
    assert all(reference.target_key == lib_b_count.key for reference in lib_b_count_references)
    ordered_keys = [(reference.owner, reference.offset) for reference in lib_b_count_references]
    assert ordered_keys == sorted(ordered_keys)

    missing = index.usages_of("MissingName", unit="Main")
    assert len(missing) == 1
    assert missing[0].target_key is None
    assert missing[0].unresolved_reason is UnresolvedReason.NO_SELECTED_OWNER
    unknown_field = index.usages_of("Data.Nope", unit="Main")[0]
    assert unknown_field.target_key is None
    assert unknown_field.unresolved_reason is UnresolvedReason.UNKNOWN_FIELD
    ghost = index.calls_by_name("Ghost", unit="Main")
    assert len(ghost) == 1
    assert ghost[0].call_kind is CallKind.UNKNOWN
    assert ghost[0].signature is None
    assert ghost[0].target is None
    assert ghost[0].unresolved_reason is UnresolvedReason.UNKNOWN_RULE
    assert index.accesses_to(lib_a_count.key) == ()


def test_sorted_limits_validation_and_graphics_source_maps() -> None:
    index = _project().index
    suffix = index.definitions_by_suffix("Count", kind=SymbolKind.FIELD)
    assert index.definitions_by_suffix("Count", kind=SymbolKind.FIELD, limit=2) == suffix[:2]
    calls = index.calls_by_name("Abs")
    assert index.calls_by_name("Abs", limit=1) == calls[:1]
    keys = index.definitions_of("Count", kind=SymbolKind.FIELD, unit="LibB")
    lib_b_count = keys[0]
    references = index.references_to(lib_b_count.key)
    assert index.references_to(lib_b_count.key, limit=1) == references[:1]
    output = index.definitions_of("Output", kind=SymbolKind.VARIABLE, unit="Main")[0]
    writes = index.writes_for(output.key)
    assert index.writes_for(output.key, limit=1) == writes[:1]

    limited_calls = (
        lambda: index.definitions_of("Output", limit=0),
        lambda: index.definitions_by_suffix("put", limit=0),
        lambda: index.definitions_at("Main", 1, limit=0),
        lambda: index.defined_names(limit=0),
        lambda: index.references_to("missing", limit=0),
        lambda: index.references_at("Main", 1, limit=0),
        lambda: index.usages_of("Output", limit=0),
        lambda: index.calls_by_name("Abs", limit=0),
        lambda: index.calls_by_file("Main", limit=0),
        lambda: index.accesses_to("missing", limit=0),
        lambda: index.accesses_by_role(AccessRole.READ, limit=0),
        lambda: index.accesses_by_file("Main", limit=0),
        lambda: index.accesses_at("Main", 1, limit=0),
        lambda: index.writes_for("missing", limit=0),
        lambda: index.reads_for("missing", limit=0),
    )
    for call in limited_calls:
        with pytest.raises(ValueError, match="positive integer"):
            call()
    with pytest.raises(ValueError, match="positive integer"):
        index.definitions_of("Output", limit=invalid_value(True))

    graphics_program = SattLineProgram(
        name="GraphicsUnit",
        code=parse_source_text(
            _source("GraphicsUnit", locals_="   Speed: real;\n"),
            log_failures=False,
        ),
        source_path=Path("/x/GraphicsUnit.s"),
        graphics=parse_graphics_text("Var meta 5 Speed\n"),
    )
    graphics_index = SattLineProject.from_programs({"GraphicsUnit": graphics_program}).index
    graphics_ref = next(
        reference
        for reference in graphics_index.references_for("GraphicsUnit")
        if reference.origin is ReferenceOrigin.GRAPHICS
    )
    assert graphics_ref.span is not None
    graphics_file = graphics_ref.file or "GraphicsUnit.g"
    assert graphics_ref in graphics_index.references_at(
        graphics_file,
        graphics_ref.span.line,
        graphics_ref.span.column,
    )

    missing_origin_program = SattLineProgram(
        name="NoOrigin",
        code=parse_source_text(_source("NoOrigin", locals_="   Speed: real;\n"), log_failures=False),
        graphics=parse_graphics_text("Var meta 5 Speed\n"),
    )
    missing_origin_index = SattLineProject.from_programs({"NoOrigin": missing_origin_program}).index
    assert missing_origin_index.usages_of("Speed", unit="NoOrigin") == ()
