"""Wave 3 generated sequence declaration tests.

Each test pins one part of the generated SFC declaration contract: ordinary
typed variables and record-table datatypes, timer and non-timer variants,
recursive traversal, unnamed and duplicate handling, and field availability
driven by the record tables and sequence capabilities.
"""

from __future__ import annotations

from sattline_parser.api import parse_source_text
from sattline_parser.models.ast_model import (
    ModuleCode,
    SFCStep,
    SFCTransition,
    Variable,
)
from sattline_parser.names import fold_identifier
from sattline_parser.validation.sequence_declarations import (
    FieldAvailability,
    GeneratedSequenceDeclaration,
    SequenceKind,
    _record_has_field,
    available_fields,
    collect_sequence_declarations,
    field_status,
)

from .._typing_support import invalid_value

_HEADER = (
    '"Syntax version 2.23, date: 2026-12-15-12:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-12-15-12:00:00.000, name: Wave3Sequences"\n'
)


def _source(module_code_body: str) -> str:
    return (
        _HEADER
        + "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        + "LOCALVARIABLES\n"
        + "   Flag: boolean := False;\n"
        + "ModuleDef\n"
        + "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "ModuleCode\n"
        + module_code_body
        + "\nENDDEF (*BasePicture*);\n"
    )


def _module_code(body: str) -> ModuleCode:
    picture = parse_source_text(_source(body), log_failures=False)
    modulecode = picture.modulecode
    assert modulecode is not None
    return modulecode


def _declarations(body: str) -> tuple[GeneratedSequenceDeclaration, ...]:
    return collect_sequence_declarations(_module_code(body))


def _by_name(
    declarations: tuple[GeneratedSequenceDeclaration, ...],
) -> dict[str, GeneratedSequenceDeclaration]:
    return {fold_identifier(declaration.name): declaration for declaration in declarations}


def test_named_elements_become_ordinary_typed_variables() -> None:
    body = (
        "   SEQUENCE Flow\n"
        "      SEQINITSTEP Start\n"
        "      SEQTRANSITION Gate WAIT_FOR Flag\n"
        "      SEQSTEP Run\n"
        "   ENDSEQUENCE\n"
    )
    modulecode = _module_code(body)
    declarations = collect_sequence_declarations(modulecode)

    assert [declaration.name for declaration in declarations] == ["Flow", "Start", "Gate", "Run"]
    assert [declaration.kind for declaration in declarations] == [
        SequenceKind.SEQUENCE,
        SequenceKind.INIT_STEP,
        SequenceKind.TRANSITION,
        SequenceKind.STEP,
    ]
    assert [declaration.datatype for declaration in declarations] == [
        "SeqListAttributes",
        "InitStepStatus",
        "TransitionStatus",
        "StepStatus",
    ]
    for declaration in declarations:
        assert isinstance(declaration.variable, Variable)
        assert declaration.variable.name == declaration.name
        assert declaration.variable.datatype_text == declaration.datatype
        assert declaration.variable.global_var is False
        assert declaration.variable.const is False
        assert declaration.variable.state is False
        assert declaration.variable.opsave is False
        assert declaration.variable.secure is False
        assert declaration.variable.init_value is None
        assert declaration.declaration_span is not None
        assert declaration.variable.declaration_span == declaration.declaration_span

    sequences = modulecode.sequences
    assert sequences is not None
    sequence = sequences[0]
    assert declarations[0].declaration_span == sequence.declaration_span
    start = next(item for item in sequence.code if isinstance(item, SFCStep) and item.name == "Start")
    gate = next(item for item in sequence.code if isinstance(item, SFCTransition) and item.name == "Gate")
    run = next(item for item in sequence.code if isinstance(item, SFCStep) and item.name == "Run")
    assert declarations[1].declaration_span == start.span
    assert declarations[2].declaration_span == gate.span
    assert declarations[3].declaration_span == run.span


def test_timer_and_non_timer_datatypes_and_enclosing_flags() -> None:
    body = (
        "   SEQUENCE Plain\n"
        "      SEQINITSTEP PlainInit\n"
        "      SEQSTEP PlainStep\n"
        "   ENDSEQUENCE\n"
        "   SEQUENCE Timed (SeqTimer)\n"
        "      SEQINITSTEP TimedInit\n"
        "      SEQSTEP TimedStep\n"
        "   ENDSEQUENCE\n"
        "   SEQUENCE Controlled (SeqControl)\n"
        "      SEQSTEP ControlledStep\n"
        "   ENDSEQUENCE\n"
        "   SEQUENCE Both (SeqControl, SeqTimer)\n"
        "      SEQINITSTEP BothInit\n"
        "      SEQSTEP BothStep\n"
        "      SEQTRANSITION BothTr WAIT_FOR Flag\n"
        "   ENDSEQUENCE\n"
    )
    declarations = _by_name(_declarations(body))

    expected = {
        "Plain": ("SeqListAttributes", False, False),
        "PlainInit": ("InitStepStatus", False, False),
        "PlainStep": ("StepStatus", False, False),
        "Timed": ("SeqListAttributes", False, True),
        "TimedInit": ("TimerInitStepStatus", False, True),
        "TimedStep": ("TimerStepStatus", False, True),
        "Controlled": ("SeqListAttributes", True, False),
        "ControlledStep": ("StepStatus", True, False),
        "Both": ("SeqListAttributes", True, True),
        "BothInit": ("TimerInitStepStatus", True, True),
        "BothStep": ("TimerStepStatus", True, True),
        "BothTr": ("TransitionStatus", True, True),
    }
    assert set(declarations) == {fold_identifier(name) for name in expected}
    for name, (datatype, seqcontrol, seqtimer) in expected.items():
        declaration = declarations[fold_identifier(name)]
        assert declaration.datatype == datatype
        assert declaration.variable.datatype_text == datatype
        assert declaration.seqcontrol is seqcontrol
        assert declaration.seqtimer is seqtimer


def test_nested_branches_and_wrappers_are_traversed() -> None:
    body = (
        "   SEQUENCE Main (SeqControl, SeqTimer)\n"
        "      SEQINITSTEP Start\n"
        "      SEQTRANSITION TrStart WAIT_FOR Flag\n"
        "      ALTERNATIVESEQ\n"
        "         SEQTRANSITION AltEntry WAIT_FOR Flag\n"
        "         ALTERNATIVEBRANCH\n"
        "            SEQSTEP AltStep\n"
        "            SEQTRANSITION AltExit WAIT_FOR Flag\n"
        "         ALTERNATIVEBRANCH\n"
        "            SEQSTEP AltStep2\n"
        "            SEQTRANSITION AltExit2 WAIT_FOR Flag\n"
        "      ENDALTERNATIVE\n"
        "      PARALLELSEQ\n"
        "         SEQSTEP ParEntry\n"
        "         PARALLELBRANCH\n"
        "            SEQSTEP ParA\n"
        "            SEQTRANSITION ParTrA WAIT_FOR Flag\n"
        "         PARALLELBRANCH\n"
        "            SEQSTEP ParB\n"
        "            SEQTRANSITION ParTrB WAIT_FOR Flag\n"
        "      ENDPARALLEL\n"
        "      SUBSEQUENCE Work\n"
        "         SEQSTEP WorkStep\n"
        "         SEQTRANSITION WorkTr WAIT_FOR Flag\n"
        "      ENDSUBSEQUENCE\n"
        "      SUBSEQSTEP SubGroup\n"
        "         SEQSTEP GroupInner\n"
        "      ENDSUBSEQSTEP\n"
        "      SUBSEQTRANSITION TrGroup\n"
        "         SEQTRANSITION InnerTr WAIT_FOR Flag\n"
        "         SEQSTEP InnerStep\n"
        "      ENDSUBSEQTRANSITION\n"
        "   ENDSEQUENCE\n"
    )
    declarations = _declarations(body)
    assert [declaration.name for declaration in declarations] == [
        "Main",
        "Start",
        "TrStart",
        "AltEntry",
        "AltStep",
        "AltExit",
        "AltStep2",
        "AltExit2",
        "ParEntry",
        "ParA",
        "ParTrA",
        "ParB",
        "ParTrB",
        "WorkStep",
        "WorkTr",
        "GroupInner",
        "InnerTr",
        "InnerStep",
    ]
    assert not {"Work", "SubGroup", "TrGroup"} & {declaration.name for declaration in declarations}
    by_name = _by_name(declarations)
    assert by_name[fold_identifier("Main")].kind is SequenceKind.SEQUENCE
    assert by_name[fold_identifier("Start")].kind is SequenceKind.INIT_STEP
    assert by_name[fold_identifier("Start")].datatype == "TimerInitStepStatus"
    for name in ("AltStep", "AltStep2", "ParA", "ParB", "WorkStep", "GroupInner", "InnerStep"):
        declaration = by_name[fold_identifier(name)]
        assert declaration.kind is SequenceKind.STEP
        assert declaration.datatype == "TimerStepStatus"
        assert declaration.seqcontrol is True
        assert declaration.seqtimer is True
    for name in ("TrStart", "AltEntry", "AltExit", "AltExit2", "ParTrA", "ParTrB", "WorkTr", "InnerTr"):
        assert by_name[fold_identifier(name)].kind is SequenceKind.TRANSITION
        assert by_name[fold_identifier(name)].datatype == "TransitionStatus"


def test_unnamed_elements_and_unnamed_sequence_are_skipped() -> None:
    body = (
        "   SEQUENCE Main (SeqControl)\n"
        "      SEQINITSTEP\n"
        "      SEQTRANSITION WAIT_FOR Flag\n"
        "      SEQSTEP\n"
        "      SUBSEQUENCE Wrapper\n"
        "         SEQSTEP Inner\n"
        "      ENDSUBSEQUENCE\n"
        "   ENDSEQUENCE\n"
        "   SEQUENCE\n"
        "      SEQSTEP OnlyStep\n"
        "   ENDSEQUENCE\n"
    )
    declarations = _declarations(body)
    assert [declaration.name for declaration in declarations] == ["Main", "Inner", "OnlyStep"]
    assert [declaration.kind for declaration in declarations] == [
        SequenceKind.SEQUENCE,
        SequenceKind.STEP,
        SequenceKind.STEP,
    ]


def test_duplicate_folded_names_keep_the_first_declaration_cp1252() -> None:
    assert fold_identifier("Straße") == fold_identifier("STRAßE")
    assert fold_identifier("Straße") != fold_identifier("STRASSE")
    body = (
        "   SEQUENCE Main (SeqControl, SeqTimer)\n"
        "      SEQINITSTEP Start\n"
        "      SEQTRANSITION First WAIT_FOR Flag\n"
        "      SEQSTEP Straße\n"
        "      SEQTRANSITION First WAIT_FOR Flag\n"
        "      SEQSTEP STRAßE\n"
        "      SEQTRANSITION Second WAIT_FOR Flag\n"
        "      SEQSTEP STRASSE\n"
        "      SEQTRANSITION second WAIT_FOR Flag\n"
        "   ENDSEQUENCE\n"
    )
    declarations = _declarations(body)
    assert [declaration.name for declaration in declarations] == [
        "Main",
        "Start",
        "First",
        "Straße",
        "Second",
        "STRASSE",
    ]
    by_name = _by_name(declarations)
    assert by_name[fold_identifier("Straße")].datatype == "TimerStepStatus"
    assert by_name[fold_identifier("STRASSE")].datatype == "TimerStepStatus"
    assert by_name[fold_identifier("First")].kind is SequenceKind.TRANSITION


def test_module_without_sequences_produces_no_declarations() -> None:
    modulecode = _module_code("   EQUATIONBLOCK Main :\n      Flag = True;\n")
    assert modulecode.sequences is None
    assert collect_sequence_declarations(modulecode) == ()


def test_comments_inside_sequence_body_are_ignored() -> None:
    body = (
        "   SEQUENCE Main\n"
        "      (* before *)\n"
        "      SEQSTEP One\n"
        "      (* between *)\n"
        "      SEQSTEP Two\n"
        "   ENDSEQUENCE\n"
    )
    declarations = _declarations(body)
    assert [declaration.name for declaration in declarations] == ["Main", "One", "Two"]


def test_step_and_transition_field_availability() -> None:
    body = (
        "   SEQUENCE Plain\n"
        "      SEQINITSTEP Init\n"
        "      SEQTRANSITION Tr WAIT_FOR Flag\n"
        "      SEQSTEP Step\n"
        "   ENDSEQUENCE\n"
        "   SEQUENCE Timed (SeqTimer)\n"
        "      SEQINITSTEP TimedInit\n"
        "      SEQTRANSITION TimedTr WAIT_FOR Flag\n"
        "      SEQSTEP TimedStep\n"
        "   ENDSEQUENCE\n"
    )
    declarations = _by_name(_declarations(body))
    assert declarations[fold_identifier("Init")].field_status("X") == (FieldAvailability.AVAILABLE, None)

    for name in ("Init", "Step"):
        declaration = declarations[fold_identifier(name)]
        for field in ("X", "Transit", "Disable", "x", "TRANSIT", "DiSaBlE"):
            assert field_status(declaration, field) == (FieldAvailability.AVAILABLE, None)
        for field in ("T", "t"):
            assert field_status(declaration, field) == (FieldAvailability.UNAVAILABLE, "SeqTimer")
        for field in ("Hold", "Block", "Bogus"):
            assert field_status(declaration, field) == (FieldAvailability.UNAVAILABLE, None)
        assert available_fields(declaration) == ("X", "transit", "disable")

    for name in ("TimedInit", "TimedStep"):
        declaration = declarations[fold_identifier(name)]
        for field in ("X", "Transit", "Disable", "T", "t"):
            assert field_status(declaration, field) == (FieldAvailability.AVAILABLE, None)
        assert available_fields(declaration) == ("X", "transit", "disable", "T")

    for name in ("Tr", "TimedTr"):
        declaration = declarations[fold_identifier(name)]
        for field in ("Block", "Force", "ForceBack", "bLoCk", "FORCE", "forceback"):
            assert field_status(declaration, field) == (FieldAvailability.AVAILABLE, None)
        for field in ("X", "T", "Bogus"):
            assert field_status(declaration, field) == (FieldAvailability.UNAVAILABLE, None)
        assert available_fields(declaration) == ("block", "force", "forceback")


def test_sequence_control_and_timer_field_availability() -> None:
    body = (
        "   SEQUENCE Plain\n"
        "      SEQSTEP S1\n"
        "   ENDSEQUENCE\n"
        "   SEQUENCE Control (SeqControl)\n"
        "      SEQSTEP S2\n"
        "   ENDSEQUENCE\n"
        "   SEQUENCE Timer (SeqTimer)\n"
        "      SEQSTEP S3\n"
        "   ENDSEQUENCE\n"
        "   SEQUENCE Both (SeqControl, SeqTimer)\n"
        "      SEQSTEP S4\n"
        "   ENDSEQUENCE\n"
    )
    declarations = _by_name(_declarations(body))
    control_fields = ("Hold", "Reset", "Disable", "Reseted", "Check")
    timer_fields = ("TimedOut", "MaxTime")

    plain = declarations[fold_identifier("Plain")]
    for field in control_fields:
        assert field_status(plain, field) == (FieldAvailability.UNAVAILABLE, "SeqControl")
    for field in timer_fields:
        assert field_status(plain, field) == (FieldAvailability.UNAVAILABLE, "SeqTimer")
    assert field_status(plain, "Bogus") == (FieldAvailability.UNAVAILABLE, None)
    assert available_fields(plain) == ()

    control = declarations[fold_identifier("Control")]
    for field in (*control_fields, "hOlD", "RESET", "dIsAbLe", "RESETED", "check"):
        assert field_status(control, field) == (FieldAvailability.AVAILABLE, None)
    for field in timer_fields:
        assert field_status(control, field) == (FieldAvailability.UNAVAILABLE, "SeqTimer")
    assert available_fields(control) == ("Reset", "Reseted", "Hold", "Disable", "Check")

    timer = declarations[fold_identifier("Timer")]
    for field in control_fields:
        assert field_status(timer, field) == (FieldAvailability.UNAVAILABLE, "SeqControl")
    for field in (*timer_fields, "tImEdOuT", "MAXTIME"):
        assert field_status(timer, field) == (FieldAvailability.AVAILABLE, None)
    assert available_fields(timer) == ("TimedOut", "MaxTime")

    both = declarations[fold_identifier("Both")]
    for field in (*control_fields, *timer_fields):
        assert field_status(both, field) == (FieldAvailability.AVAILABLE, None)
    assert field_status(both, "Bogus") == (FieldAvailability.UNAVAILABLE, None)
    assert available_fields(both) == (
        "Reset",
        "Reseted",
        "Hold",
        "Disable",
        "Check",
        "TimedOut",
        "MaxTime",
    )


def test_unmodelled_and_unconfirmed_combinations_are_unproven() -> None:
    unknown_shape = GeneratedSequenceDeclaration(
        name="Odd",
        kind=SequenceKind.STEP,
        variable=Variable(name="Odd", datatype="UnknownStatus"),
        datatype="UnknownStatus",
        seqcontrol=False,
        seqtimer=False,
        declaration_span=None,
    )
    for field in ("X", "T", "Bogus"):
        status, reason = field_status(unknown_shape, field)
        assert status is FieldAvailability.UNPROVEN
        assert reason is not None

    mismatched = GeneratedSequenceDeclaration(
        name="Weird",
        kind=SequenceKind.SEQUENCE,
        variable=Variable(name="Weird", datatype="StepStatus"),
        datatype="StepStatus",
        seqcontrol=True,
        seqtimer=True,
        declaration_span=None,
    )
    status, reason = field_status(mismatched, "Hold")
    assert status is FieldAvailability.UNPROVEN
    assert reason is not None
    status, reason = field_status(mismatched, "X")
    assert status is FieldAvailability.UNPROVEN
    assert reason is not None
    status, reason = field_status(mismatched, "TimedOut")
    assert status is FieldAvailability.UNPROVEN
    assert reason is not None
    assert available_fields(unknown_shape) == ()

    step_claiming_timer = GeneratedSequenceDeclaration(
        name="TimerMarked",
        kind=SequenceKind.STEP,
        variable=Variable(name="TimerMarked", datatype="StepStatus"),
        datatype="StepStatus",
        seqcontrol=False,
        seqtimer=True,
        declaration_span=None,
    )
    status, reason = field_status(step_claiming_timer, "T")
    assert status is FieldAvailability.UNPROVEN
    assert reason is not None

    step_with_wrong_table = GeneratedSequenceDeclaration(
        name="WrongStep",
        kind=SequenceKind.STEP,
        variable=Variable(name="WrongStep", datatype="TransitionStatus"),
        datatype="TransitionStatus",
        seqcontrol=False,
        seqtimer=False,
        declaration_span=None,
    )
    status, reason = field_status(step_with_wrong_table, "X")
    assert status is FieldAvailability.UNPROVEN
    assert reason is not None

    invalid_kind = GeneratedSequenceDeclaration(
        name="InvalidKind",
        kind=invalid_value(FieldAvailability.AVAILABLE),
        variable=Variable(name="InvalidKind", datatype="StepStatus"),
        datatype="StepStatus",
        seqcontrol=False,
        seqtimer=False,
        declaration_span=None,
    )
    status, reason = field_status(invalid_kind, "X")
    assert status is FieldAvailability.UNPROVEN
    assert reason is not None

    assert _record_has_field(None, fold_identifier("X")) is False

    folded_datatype = GeneratedSequenceDeclaration(
        name="Casefold",
        kind=SequenceKind.STEP,
        variable=Variable(name="Casefold", datatype="stepstatus"),
        datatype="stepstatus",
        seqcontrol=False,
        seqtimer=False,
        declaration_span=None,
    )
    assert field_status(folded_datatype, "x") == (FieldAvailability.AVAILABLE, None)
    assert field_status(folded_datatype, "t") == (FieldAvailability.UNAVAILABLE, "SeqTimer")


def test_no_suffix_pseudo_variables_or_program_wide_fallback() -> None:
    assert collect_sequence_declarations(None) == ()
    declarations = _declarations("   SEQUENCE Only\n      SEQSTEP\n   ENDSEQUENCE\n")
    assert [declaration.name for declaration in declarations] == ["Only"]
    assert all(declaration.name == "Only" for declaration in declarations)
    assert all("." not in declaration.name for declaration in declarations)
