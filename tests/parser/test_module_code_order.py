"""ModuleCode written-order preservation across parser, formatter, and walker."""

from __future__ import annotations

from sattline_parser import parse_source_text, walk
from sattline_parser.formatting import format_source
from sattline_parser.models.ast_model import Equation, ModuleCode, ModuleSection, Sequence
from sattline_parser.models.expressions import CodeComment
from sattline_parser.models.semantics import FieldRole, field_role, semantic_fingerprint
from sattline_parser.transformer._module_assembly_mixin import ModuleAssemblyMixin, _aggregate_sections

_HEADER = (
    '"Syntax version 2.23"\n'
    '"Original file date: ---"\n'
    '"Program date: ---, name: Interleaved"\n'
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
    "LOCALVARIABLES\n"
    "   Flag: boolean := False;\n"
    "   Other: boolean := False;\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
)


def _sequence_block(name: str, y: float) -> str:
    return (
        f"   SEQUENCE {name} COORD 0.0, {y} OBJSIZE 1.0, 1.0\n"
        f"      SEQINITSTEP {name}Init\n"
        f"      SEQTRANSITION {name}Done WAIT_FOR Flag\n"
        "   ENDSEQUENCE\n"
    )


def _equation_block(name: str, y: float, target: str) -> str:
    return f"   EQUATIONBLOCK {name} COORD 0.0, {y} OBJSIZE 1.0, 1.0 :\n      {target} = True;\n"


_INTERLEAVED_SOURCE = (
    _HEADER
    + "ModuleCode\n"
    + _equation_block("FirstEq", 0.0, "Flag")
    + _sequence_block("FirstSeq", 1.0)
    + _equation_block("SecondEq", 2.0, "Other")
    + _sequence_block("SecondSeq", 3.0)
    + "ENDDEF (*BasePicture*);\n"
)

_REPEATED_SOURCE = (
    _HEADER
    + "ModuleCode\n"
    + _equation_block("FirstEq", 0.0, "Flag")
    + _sequence_block("FirstSeq", 1.0)
    + "ModuleCode\n"
    + _sequence_block("SecondSeq", 2.0)
    + _equation_block("SecondEq", 3.0, "Other")
    + "ENDDEF (*BasePicture*);\n"
)


def test_parsed_module_code_preserves_written_interleaving() -> None:
    picture = parse_source_text(_INTERLEAVED_SOURCE, log_failures=False)
    module_code = picture.modulecode
    assert module_code is not None
    items = module_code.items
    assert items is not None
    assert [(type(item).__name__, item.name) for item in items] == [
        ("Equation", "FirstEq"),
        ("Sequence", "FirstSeq"),
        ("Equation", "SecondEq"),
        ("Sequence", "SecondSeq"),
    ]
    assert [sequence.name for sequence in module_code.sequences or ()] == ["FirstSeq", "SecondSeq"]
    assert [equation.name for equation in module_code.equationblocks or ()] == ["FirstEq", "SecondEq"]
    assert module_code.body is items


def test_formatter_preserves_module_code_interleaving_and_round_trips() -> None:
    picture = parse_source_text(_INTERLEAVED_SOURCE, log_failures=False)

    formed = format_source(picture)

    positions = [
        formed.index(marker)
        for marker in (
            "EQUATIONBLOCK FirstEq",
            "SEQUENCE FirstSeq",
            "EQUATIONBLOCK SecondEq",
            "SEQUENCE SecondSeq",
        )
    ]
    assert positions == sorted(positions)
    reparsed = parse_source_text(formed, log_failures=False)
    assert reparsed == picture


def test_manual_module_code_derives_items_and_aggregates() -> None:
    sequence = Sequence(name="Seq", type="SEQUENCE", position=(0.0, 0.0), size=(1.0, 1.0), code=[])
    equation = Equation(name="Eq")

    from_aggregates = ModuleCode(sequences=[sequence], equationblocks=[equation])
    assert from_aggregates.items == [sequence, equation]
    assert from_aggregates.sequences == [sequence]
    assert from_aggregates.equationblocks == [equation]
    assert from_aggregates.body is from_aggregates.items

    from_items = ModuleCode(items=[equation, sequence])
    assert from_items.items == [equation, sequence]
    assert from_items.sequences == [sequence]
    assert from_items.equationblocks == [equation]
    assert from_items.body is from_items.items

    empty = ModuleCode()
    assert empty.items is None
    assert empty.sequences is None
    assert empty.equationblocks is None
    assert empty.body is None


def test_repeated_module_code_sections_preserve_order_across_sections() -> None:
    picture = parse_source_text(_REPEATED_SOURCE, log_failures=False)
    assert [section.kind for section in picture.sections] == ["localvariables", "moduledef", "modulecode", "modulecode"]
    module_code = picture.modulecode
    assert module_code is not None
    items = module_code.items
    assert items is not None
    assert [(type(item).__name__, item.name) for item in items] == [
        ("Equation", "FirstEq"),
        ("Sequence", "FirstSeq"),
        ("Sequence", "SecondSeq"),
        ("Equation", "SecondEq"),
    ]
    assert [sequence.name for sequence in module_code.sequences or ()] == ["FirstSeq", "SecondSeq"]
    assert [equation.name for equation in module_code.equationblocks or ()] == ["FirstEq", "SecondEq"]

    formed = format_source(picture)
    positions = [
        formed.index(marker)
        for marker in (
            "EQUATIONBLOCK FirstEq",
            "SEQUENCE FirstSeq",
            "SEQUENCE SecondSeq",
            "EQUATIONBLOCK SecondEq",
        )
    ]
    assert positions == sorted(positions)
    assert parse_source_text(formed, log_failures=False) == picture


def test_semantic_fingerprint_distinguishes_module_code_item_order_and_ignores_comments() -> None:
    sequence = Sequence(name="Seq", type="SEQUENCE", position=(0.0, 0.0), size=(1.0, 1.0), code=[])
    equation = Equation(name="Eq")
    equation_first = ModuleCode(items=[equation, sequence])
    sequence_first = ModuleCode(items=[sequence, equation])

    assert semantic_fingerprint(equation_first) != semantic_fingerprint(sequence_first)
    assert field_role(ModuleCode, "items") is FieldRole.SEMANTIC

    commented_sequence = Sequence(
        name="Seq",
        type="SEQUENCE",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=[CodeComment("(* note *)")],
    )
    commented = ModuleCode(items=[commented_sequence, equation])
    uncommented = ModuleCode(items=[sequence, equation])
    assert semantic_fingerprint(commented) == semantic_fingerprint(uncommented)


def test_manual_module_code_empty_and_single_kind_combinations() -> None:
    sequence = Sequence(name="Seq", type="SEQUENCE", position=(0.0, 0.0), size=(1.0, 1.0), code=[])
    equation = Equation(name="Eq")

    empty_aggregates = ModuleCode(sequences=[], equationblocks=[])
    assert empty_aggregates.items is None
    assert empty_aggregates.sequences == []
    assert empty_aggregates.equationblocks == []
    assert empty_aggregates.body is None

    only_sequence = ModuleCode(items=[sequence])
    assert only_sequence.sequences == [sequence]
    assert only_sequence.equationblocks is None

    only_equation = ModuleCode(items=[equation])
    assert only_equation.sequences is None
    assert only_equation.equationblocks == [equation]


def test_aggregate_sections_skips_none_and_empty_module_code_sections() -> None:
    assert ModuleAssemblyMixin is not None
    sections = [
        ModuleSection(kind="modulecode", modulecode=None),
        ModuleSection(kind="modulecode", modulecode=ModuleCode()),
    ]
    aggregated = _aggregate_sections(sections)
    assert aggregated.modulecode is not None
    assert aggregated.modulecode.items is None
    assert aggregated.modulecode.sequences is None
    assert aggregated.modulecode.equationblocks is None


def test_walk_visits_module_code_items_once_in_written_order() -> None:
    picture = parse_source_text(_INTERLEAVED_SOURCE, log_failures=False)
    module_code = picture.modulecode
    assert module_code is not None
    items = module_code.items
    assert items is not None

    events = [event for event in walk(module_code) if isinstance(event.node, (Sequence, Equation))]

    assert len(events) == len(items)
    assert all(event.node is item for event, item in zip(events, items, strict=True))
    assert [event.relation for event in events] == [f"items[{index}]" for index in range(len(items))]
    assert [event.field for event in events] == ["items"] * len(items)
