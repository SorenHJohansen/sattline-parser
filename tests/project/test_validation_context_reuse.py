"""Per-load validation context reuse and owner isolation tests."""

from __future__ import annotations

from pathlib import Path

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import DataType
from sattline_parser.project import LoadMode, LoadValidation, SattLineProject
from sattline_parser.project.models import SattLineProgram
from sattline_parser.project.scope import ProjectValidator
from sattline_parser.validation.context import ValidationLoadContext

from ._support import write_file

_HEADER = """\"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: {name}"
"""


def _source(
    name: str,
    *,
    typedefs: str = "",
    locals_block: str = "",
    module_code: str = "",
) -> str:
    return (
        _HEADER.format(name=name)
        + f"""
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
{typedefs}{locals_block}
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
{module_code}ENDDEF (*BasePicture*);
"""
    )


def _record(name: str, field_type: str) -> str:
    return f"   {name} = RECORD DateCode_ 1\n      Value: {field_type};\n   ENDDEF (*{name}*);\n"


def test_load_many_shares_validation_context_construction_across_targets(
    tmp_path: Path,
) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    records = "TYPEDEFINITIONS\n" + "".join(_record(f"Rec{index}", "integer") for index in range(4))
    write_file(root, "Shared.s", _source("Shared", typedefs=records))
    consumers = [f"Consumer{index}" for index in range(6)]
    for name in consumers:
        write_file(
            root,
            f"{name}.s",
            _source(
                name,
                locals_block="LOCALVARIABLES\n   Local: integer := 0;\n   Data: Rec3;\n",
                module_code=(
                    "ModuleCode\n   EQUATIONBLOCK Eq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n      Local = Abs(Local);\n"
                ),
            ),
        )
        write_file(root, f"{name}.l", "Shared\n")

    results = SattLineProject.load_many(
        [root],
        mode=LoadMode.DRAFT,
        targets=consumers,
        validate=LoadValidation.FULL,
    )

    assert all(result.ok for result in results.values())
    projects = [result.project for result in results.values()]
    assert all(project is not None for project in projects)
    contexts = {id(project.validation_context) for project in projects if project is not None}
    assert len(contexts) == 1
    shared_context = next(project.validation_context for project in projects if project is not None)
    validation_occurrences = sum(len(project.programs()) for project in projects if project is not None)
    assert validation_occurrences == 12
    assert len(shared_context._unit_contexts) == 7
    assert len(shared_context._unit_contexts) < validation_occurrences
    assert len(shared_context._record_defs) == 4
    assert len(shared_context._declarations) == 7
    for result in results.values():
        project = result.project
        assert project is not None
        assert all(program.diagnostics == () for program in project.programs().values())

    repeated = SattLineProject.load_many(
        [root],
        mode=LoadMode.DRAFT,
        targets=consumers,
        validate=LoadValidation.FULL,
    )
    for name in consumers:
        first = results[name].project
        second = repeated[name].project
        assert first is not None and second is not None
        assert {key: program.diagnostics for key, program in first.programs().items()} == {
            key: program.diagnostics for key, program in second.programs().items()
        }


def test_same_name_nested_records_do_not_leak_across_libraries_or_units(tmp_path: Path) -> None:
    root_a = tmp_path / "LibA"
    root_b = tmp_path / "LibB"
    root_a.mkdir()
    root_b.mkdir()

    def unit(name: str, value_type: str, value: str) -> str:
        typedefs = (
            "TYPEDEFINITIONS\n" + _record("SharedRec", value_type) + "   Wrapper = RECORD DateCode_ 1\n"
            "      Inner: SharedRec;\n"
            "   ENDDEF (*Wrapper*);\n"
        )
        return _source(
            name,
            typedefs=typedefs,
            locals_block="LOCALVARIABLES\n   Data: Wrapper;\n",
            module_code=(
                "ModuleCode\n"
                "   EQUATIONBLOCK Eq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
                f"      Data.Inner.Value = {value};\n"
            ),
        )

    write_file(root_a, "Alpha.s", unit("Alpha", "integer", "1"))
    write_file(root_a, "Gamma.s", unit("Gamma", "boolean", "True"))
    write_file(root_b, "Beta.s", unit("Beta", "real", "1.0"))

    project = SattLineProject.load(
        [root_a, root_b],
        mode=LoadMode.DRAFT,
        targets=("Alpha", "Gamma", "Beta"),
        validate=LoadValidation.FULL,
    )

    assert set(project.programs()) == {"alpha", "gamma", "beta"}
    assert {name: project.get(name).diagnostics for name in ("Alpha", "Gamma", "Beta")} == {
        "Alpha": (),
        "Gamma": (),
        "Beta": (),
    }
    assert project.get("Alpha").library == "LibA"
    assert project.get("Gamma").library == "LibA"
    assert project.get("Beta").library == "LibB"


def test_validation_context_is_attached_per_snapshot_not_shared_globally(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(root, "Main.s", _source("Main"))
    first = SattLineProject.load([root], LoadMode.DRAFT, ("Main",), validate=LoadValidation.FULL)
    second = SattLineProject.load([root], LoadMode.DRAFT, ("Main",), validate=LoadValidation.FULL)

    assert first.validation_context is not second.validation_context
    assert len(first.validation_context._unit_contexts) == 1
    assert len(second.validation_context._unit_contexts) == 1

    program = SattLineProgram(name="Main", code=parse_source_text(_source("Main"), log_failures=False))
    direct_one = SattLineProject.from_programs({"Main": program})
    direct_two = SattLineProject.from_programs({"Main": program})
    assert direct_one.validation_context is not direct_two.validation_context
    assert direct_one.validation_context is not first.validation_context


def test_ambiguous_project_origin_refuses_owner_mapping(tmp_path: Path) -> None:
    program_a = SattLineProgram(
        name="A",
        code=parse_source_text(_source("A"), log_failures=False),
        source_path=tmp_path / "Same.s",
        library="Lib",
    )
    program_b = SattLineProgram(
        name="B",
        code=parse_source_text(_source("B"), log_failures=False),
        source_path=tmp_path / "Same.s",
        library="Lib",
    )
    for program in (program_a, program_b):
        program.code.origin_file = "Same.s"
        program.code.origin_lib = "Lib"
    registry = {"a": program_a, "b": program_b}
    context = ValidationLoadContext()
    validator = ProjectValidator(
        validate=LoadValidation.NONE,
        registry=registry,
        resolved_dependencies={"a": (), "b": ()},
        target_plan_keys=set(),
        validation_context=context,
    )
    owner_of, _record_resolver = validator._validation_owner_hooks("a")
    external = DataType(name="Shared", description=None, datecode=None, origin_file="Same.s", origin_lib="Lib")

    assert owner_of(external, False) == ("external", "Same.s", "Lib")
    assert owner_of(external, True) == ("unit", "a", None)
    assert context.owner_key_for_origin("Same.s", "Lib") is None


def test_same_filename_in_distinct_project_libraries_maps_to_each_owner(tmp_path: Path) -> None:
    program_a = SattLineProgram(
        name="A",
        code=parse_source_text(_source("A"), log_failures=False),
        source_path=tmp_path / "LibA" / "Same.s",
        library="LibA",
    )
    program_b = SattLineProgram(
        name="B",
        code=parse_source_text(_source("B"), log_failures=False),
        source_path=tmp_path / "LibB" / "Same.s",
        library="LibB",
    )
    for program, file_name, library in (
        (program_a, "Same.s", "LibA"),
        (program_b, "Same.s", "LibB"),
    ):
        program.code.origin_file = file_name
        program.code.origin_lib = library
    context = ValidationLoadContext()
    validator = ProjectValidator(
        validate=LoadValidation.NONE,
        registry={"a": program_a, "b": program_b},
        resolved_dependencies={"a": (), "b": ()},
        target_plan_keys=set(),
        validation_context=context,
    )
    owner_of_a, _ = validator._validation_owner_hooks("a")
    from_a = DataType(name="Shared", description=None, datecode=None, origin_file="Same.s", origin_lib="LibA")
    from_b = DataType(name="Shared", description=None, datecode=None, origin_file="Same.s", origin_lib="LibB")

    assert owner_of_a(from_a, False) == ("unit", "a", None)
    assert owner_of_a(from_b, False) == ("unit", "b", None)
