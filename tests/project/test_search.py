from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from sattline_parser import parse_source_text
from sattline_parser._json_types import JsonObject, require_json_object
from sattline_parser.ast import (
    FuncCall,
    ModuleHeader,
    ModuleTypeInstance,
    SourceSpan,
    Variable,
    VarRef,
    WalkEvent,
    walk,
)
from sattline_parser.outcomes import OutcomeKind, OutcomeReason
from sattline_parser.project import (
    CallKind,
    ReferenceOrigin,
    ResolvedCall,
    ResolvedReference,
    SattLineProgram,
    SattLineProject,
    SymbolKind,
    UnresolvedReason,
)
from sattline_parser.project import search as search_module
from sattline_parser.project.search import (
    PatternSyntaxError,
    SequenceItems,
    SequenceLength,
    StructuralPattern,
    StructuralSearchError,
    parse_structural_pattern,
    search_structural,
    structural_node_catalog,
)

from .._typing_support import assert_isinstance, invalid_value
from .test_facts import _MAIN_SOURCE, _OTHER_SOURCE


def _program(name: str, source: str) -> SattLineProgram:
    return SattLineProgram(name=name, code=parse_source_text(source, log_failures=False))


def _project() -> SattLineProject:
    return SattLineProject.from_programs(
        {
            "Main": _program("Main", _MAIN_SOURCE),
            "Other": _program("Other", _OTHER_SOURCE),
        }
    )


def _pattern(value: str) -> StructuralPattern:
    return parse_structural_pattern(value)


def _obj(value: object) -> JsonObject:
    return require_json_object(value)


def test_pattern_parser_normalizes_supported_constraints() -> None:
    simple = _pattern('{"node": "VarRef"}')
    assert simple.node == "VarRef"
    assert dict(simple.fields) == {}
    assert simple.to_json() == {"node": "VarRef", "fields": {}}

    pattern = _pattern(
        '{"node": "FuncCall", "fields": {'
        '"name": "Abs", "args": {"items": [{"node": "VarRef", "fields": {"name": "SpeedRef"}}]}, '
        '"span": null}}'
    )
    assert pattern.fields["name"] == "Abs"
    assert isinstance(pattern.fields["args"], SequenceItems)
    assert pattern.fields["span"] is None
    document = pattern.to_json()
    assert document["node"] == "FuncCall"
    assert document["fields"] == {
        "name": "Abs",
        "args": {"items": [{"node": "VarRef", "fields": {"name": "SpeedRef"}}]},
        "span": None,
    }

    length = _pattern('{"node": "FuncCall", "fields": {"args": {"length": 0}}}')
    length_constraint = assert_isinstance(length.fields["args"], SequenceLength)
    assert length_constraint == SequenceLength(0)
    assert length_constraint.to_json() == {"length": 0}
    assert SequenceItems((1, "x", True, None, 2.0)).to_json() == {"items": [1, "x", True, None, 2.0]}
    assert StructuralPattern("VarRef").to_json() == {"node": "VarRef", "fields": {}}


def test_scalar_boolean_integer_float_string_and_null_constraints() -> None:
    project = _project()

    assert (
        search_structural(
            project,
            _pattern('{"node": "Variable", "fields": {"name": "Status", "init_value": 0, "description": null}}'),
        ).count
        == 1
    )
    assert (
        search_structural(
            project,
            _pattern('{"node": "Variable", "fields": {"name": "Status", "init_value": false}}'),
        ).count
        == 0
    )
    assert (
        search_structural(
            project,
            _pattern('{"node": "Variable", "fields": {"name": "Status", "init_value": 0.0}}'),
        ).count
        == 0
    )
    assert (
        search_structural(
            project,
            _pattern('{"node": "Variable", "fields": {"name": "SpeedRef", "init_value": 50.0}}'),
        ).count
        == 1
    )
    assert (
        search_structural(
            project,
            _pattern('{"node": "Variable", "fields": {"name": "SpeedRef", "init_value": 50}}'),
        ).count
        == 0
    )
    assert (
        search_structural(
            project,
            _pattern('{"node": "Variable", "fields": {"name": "Monitored", "init_value": false}}'),
        ).count
        == 1
    )
    assert (
        search_structural(
            project,
            _pattern('{"node": "Variable", "fields": {"name": "SpeedRef", "datatype": "real"}}'),
        ).count
        == 1
    )
    assert (
        search_structural(
            project,
            _pattern('{"node": "Variable", "fields": {"name": "SpeedRef", "const": 0}}'),
        ).count
        == 0
    )


def test_nested_node_sequence_length_and_items_constraints() -> None:
    project = _project()
    assignment = _pattern(
        '{"node": "Assignment", "fields": {"target": {"node": "VarRef", "fields": {"name": "SpeedRef"}}}}'
    )
    result = search_structural(project, assignment, unit="Main")
    assert result.count == 2
    assert all(match.outcome is None for match in result.matches)
    assert all(match.module_path == ("Main",) for match in result.matches)

    wrong_target = _pattern(
        '{"node": "Assignment", "fields": {"target": {"node": "VarRef", "fields": {"name": "Nope"}}}}'
    )
    assert search_structural(project, wrong_target).count == 0

    length = _pattern('{"node": "FuncCall", "fields": {"name": "Abs", "args": {"length": 1}}}')
    length_matches = search_structural(project, length)
    assert length_matches.count >= 1
    assert all(match.node_kind == "FuncCall" for match in length_matches.matches)

    items = _pattern(
        '{"node": "FuncCall", "fields": {"name": "Abs", "args": {"items": ['
        '{"node": "VarRef", "fields": {"name": "SpeedRef"}}]}}}'
    )
    item_matches = search_structural(project, items)
    assert item_matches.count == 1
    assert item_matches.matches[0].span is not None

    wrong_items = _pattern(
        '{"node": "FuncCall", "fields": {"name": "Abs", "args": {"items": ['
        '{"node": "VarRef", "fields": {"name": "Nope"}}]}}}'
    )
    assert search_structural(project, wrong_items).count == 0
    wrong_length = _pattern('{"node": "FuncCall", "fields": {"name": "Abs", "args": {"length": 99}}}')
    assert search_structural(project, wrong_length).count == 0
    wrong_shape = _pattern('{"node": "FuncCall", "fields": {"name": {"node": "VarRef"}}}')
    assert search_structural(project, wrong_shape).count == 0
    wrong_item_count = _pattern('{"node": "FuncCall", "fields": {"args": {"items": []}}}')
    assert search_structural(project, wrong_item_count).count == 0
    non_sequence = _pattern('{"node": "VarRef", "fields": {"name": {"items": []}}}')
    assert search_structural(project, non_sequence).count == 0


def test_resolution_evidence_for_references_calls_and_moduletype_instances() -> None:
    project = _project()
    index = project.index

    resolved_var = search_structural(
        project,
        _pattern('{"node": "VarRef", "fields": {"name": "SpeedRef"}}'),
        unit="Main",
        name="speedref",
        limit=1,
    )
    assert resolved_var.count == 1
    var_match = resolved_var.matches[0]
    assert var_match.outcome is not None
    assert var_match.outcome.kind is OutcomeKind.RESOLVED
    assert var_match.target is not None
    assert index.definition(var_match.target) is not None
    assert var_match.evidence["resolution"] == {
        "fact": "reference",
        "kind": "variable",
        "origin": "source",
        "access_role": "write",
        "access_mode": "write",
        "module_path": ["Main"],
    }
    assert _obj(var_match.to_json()["outcome"])["kind"] == "resolved"
    assert "format" not in var_match.to_text()

    unresolved_var = search_structural(
        project,
        _pattern('{"node": "VarRef", "fields": {"name": "MissingVar"}}'),
        unit="Main",
    )
    assert unresolved_var.count == 1
    missing = unresolved_var.matches[0]
    assert missing.target is None
    assert missing.outcome is not None
    assert missing.outcome.kind is OutcomeKind.UNRESOLVED
    assert missing.outcome.reason is OutcomeReason.NO_SELECTED_OWNER
    assert missing.evidence["resolution"] is not None

    resolved_call = search_structural(
        project,
        _pattern('{"node": "FuncCall", "fields": {"name": "Abs"}}'),
        unit="Main",
        limit=1,
    )
    assert resolved_call.count == 1
    call_match = resolved_call.matches[0]
    assert call_match.target == "abs"
    assert call_match.outcome is not None
    assert call_match.outcome.kind is OutcomeKind.RESOLVED
    assert call_match.instance_path == ()
    call_resolution = _obj(call_match.evidence["resolution"])
    assert call_resolution["fact"] == "call"

    unknown_call = search_structural(
        project,
        _pattern('{"node": "FuncCall", "fields": {"name": "Mystery"}}'),
        unit="Main",
    )
    assert unknown_call.count == 1
    assert unknown_call.matches[0].outcome is not None
    assert unknown_call.matches[0].outcome.reason is OutcomeReason.UNKNOWN_RULE

    instance = search_structural(
        project,
        _pattern('{"node": "ModuleTypeInstance", "fields": {"moduletype_name": "Reader"}}'),
        unit="Main",
        limit=1,
    )
    assert instance.count == 1
    instance_match = instance.matches[0]
    assert instance_match.span is not None
    assert instance_match.outcome is not None
    assert instance_match.outcome.kind is OutcomeKind.RESOLVED
    assert _obj(instance_match.evidence["resolution"])["fact"] == "reference"

    unknown_instance = search_structural(
        project,
        _pattern('{"node": "ModuleTypeInstance", "fields": {"moduletype_name": "MissingType"}}'),
        unit="Main",
    )
    assert unknown_instance.count == 1
    assert unknown_instance.matches[0].outcome is not None
    assert unknown_instance.matches[0].outcome.reason is OutcomeReason.NO_SELECTED_OWNER

    named_instance = search_structural(
        project,
        _pattern('{"node": "ModuleTypeInstance", "fields": {"moduletype_name": "Reader"}}'),
        unit="Main",
        name="reader",
        limit=1,
    )
    assert named_instance.count == 1


def test_selectors_order_limit_and_empty_valid_pattern() -> None:
    project = _project()
    pattern = _pattern('{"node": "VarRef", "fields": {"name": "SpeedRef"}}')

    all_matches = search_structural(project, pattern)
    main_matches = search_structural(project, pattern, unit="Main")
    other_matches = search_structural(project, pattern, unit="Other")
    assert all_matches.matches == search_structural(project, pattern).matches
    assert {match.owner for match in main_matches.matches} == {"MAIN"}
    assert other_matches.count == 0
    other_pattern = _pattern('{"node": "VarRef", "fields": {"name": "Value"}}')
    other_matches = search_structural(project, other_pattern, unit="Other")
    assert other_matches.count >= 1
    assert {match.owner for match in other_matches.matches} == {"OTHER"}
    assert search_structural(project, other_pattern, unit="Main").count == 0
    starts = [match.span.start for match in main_matches.matches if match.span is not None]
    assert starts == sorted(starts)

    module_scoped = search_structural(
        project,
        _pattern('{"node": "FuncCall", "fields": {"name": "Abs"}}'),
        module="Main/TypeDef:Reader",
    )
    assert module_scoped.count >= 1
    assert all(match.module_path == ("Main", "TypeDef:Reader") for match in module_scoped.matches)
    assert (
        search_structural(
            project,
            _pattern('{"node": "FuncCall", "fields": {"name": "Abs"}}'),
            module=("main", "typedef:reader"),
        ).matches
        == module_scoped.matches
    )

    limited = search_structural(project, pattern, limit=1)
    assert limited.count == 1
    assert limited.matches[0] == all_matches.matches[0]
    assert list(limited) == list(limited.matches)
    assert len(limited) == 1
    assert limited.to_json()["count"] == 1

    empty = search_structural(project, _pattern('{"node": "VarRef", "fields": {"name": "NoSuchName"}}'))
    assert empty.count == 0
    assert empty.matches == ()
    assert empty.to_json() == {
        "pattern": {"node": "VarRef", "fields": {"name": "NoSuchName"}},
        "matches": [],
        "count": 0,
    }

    named = search_structural(project, _pattern('{"node": "FuncCall", "fields": {"name": "Abs"}}'), name="abs")
    assert named.count >= 1
    unnamed = search_structural(project, _pattern('{"node": "FuncCall", "fields": {"name": "Abs"}}'), name="nope")
    assert unnamed.count == 0
    assert search_structural(project, _pattern('{"node": "Assignment"}'), name="anything").count == 0

    with pytest.raises(StructuralSearchError, match="not in the loaded graph"):
        search_structural(project, pattern, unit="Missing")
    for bad_module in ("", "   "):
        with pytest.raises(StructuralSearchError, match="requires a path"):
            search_structural(project, pattern, module=bad_module)
    with pytest.raises(StructuralSearchError, match="requires a path"):
        search_structural(project, pattern, module=())
    for bad_limit in (0, -1, True):
        with pytest.raises(StructuralSearchError, match="limit must be 1 or greater"):
            search_structural(project, pattern, limit=invalid_value(bad_limit))
    with pytest.raises(TypeError, match="expected SattLineProject"):
        search_structural(invalid_value(object()), pattern)
    with pytest.raises(TypeError, match="expected StructuralPattern or str"):
        search_structural(project, invalid_value(123))


def test_search_accepts_pattern_text_and_ignores_comment_text() -> None:
    source = (
        '"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        '"Program date: 2026-06-19-12:00:00.000, name: Commented"\n'
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n"
        "LOCALVARIABLES\n"
        "   Flag: boolean := False;\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ModuleCode\n"
        "EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "   (* Abs GhostVar *)\n"
        "   (* Mystery(Flag) *)\n"
        "   Flag = True;\n"
        "ENDDEF (*BasePicture*);\n"
    )
    program = _program("Commented", source)
    project = SattLineProject.from_programs({"Commented": program})

    assert search_structural(project, '{"node": "FuncCall", "fields": {"name": "Abs"}}').count == 0
    assert search_structural(project, '{"node": "VarRef", "fields": {"name": "GhostVar"}}').count == 0
    flag = search_structural(project, '{"node": "VarRef", "fields": {"name": "Flag"}}')
    assert flag.count == 1
    assert flag.matches[0].node_kind == "VarRef"

    text = Path(search_module.__file__).read_text(encoding="utf-8")
    for forbidden in ("format_source", "format_expr", "format_module", "format_seq_nodes"):
        assert forbidden not in text


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "invalid pattern JSON"),
        ("not json", "invalid pattern JSON"),
        ("[]", "must be a JSON object"),
        ("null", "must be a JSON object"),
        ('{"fields": {}}', "requires a 'node'"),
        ('{"node": 123}', "must be a string"),
        ('{"node": "NoSuchNode"}', "unknown or unsupported node kind"),
        ('{"node": "VarRef", "extra": 1}', "unsupported pattern key"),
        ('{"node": "VarRef", "fields": []}', "must be an object"),
        ('{"node": "VarRef", "fields": {"nope": 1}}', "unsupported field"),
        ('{"node": "VarRef", "fields": {"name": ["X"]}}', "bare arrays"),
        ('{"node": "VarRef", "fields": {"name": {"regex": "X"}}}', "unsupported field constraint keys"),
        ('{"node": "VarRef", "fields": {"name": {"any": true}}}', "unsupported field constraint keys"),
        ('{"node": "VarRef", "fields": {"name": {"contains": "X"}}}', "unsupported field constraint keys"),
        ('{"node": "FuncCall", "fields": {"args": {"length": -1}}}', "non-negative integer"),
        ('{"node": "FuncCall", "fields": {"args": {"length": true}}}', "non-negative integer"),
        ('{"node": "FuncCall", "fields": {"args": {"length": 1.0}}}', "non-negative integer"),
        ('{"node": "FuncCall", "fields": {"args": {"items": {}}}}', "must be an array"),
        ('{"node": "FuncCall", "fields": {"args": {"length": 1, "items": []}}}', "unsupported field constraint keys"),
        ('{"node": "FuncCall", "fields": {"args": {}}}', "unsupported field constraint keys"),
        (
            '{"node": "VarRef", "fields": {"name": {"node": "VarRef", "fields": {"bogus": 1}}}}',
            "unsupported field",
        ),
        ('{"node": "VarRef", "node": "VarRef"}', "duplicate pattern key"),
        ('{"node": "Variable", "fields": {"init_value": NaN}}', "unsupported numeric constant"),
        ('{"node": "Variable", "fields": {"init_value": Infinity}}', "unsupported numeric constant"),
    ],
)
def test_unsupported_patterns_are_refused(text: str, message: str) -> None:
    with pytest.raises(PatternSyntaxError, match=message):
        parse_structural_pattern(text)


def test_over_deep_pattern_and_direct_model_validation_errors() -> None:
    nested: object = {"node": "VarRef"}
    for _ in range(40):
        nested = {"node": "NotOp", "fields": {"operand": nested}}
    with pytest.raises(PatternSyntaxError, match="too deep"):
        parse_structural_pattern(json.dumps(nested))

    with pytest.raises(PatternSyntaxError, match="JSON text"):
        parse_structural_pattern(invalid_value(42))
    with pytest.raises(PatternSyntaxError, match="non-negative integer"):
        SequenceLength(-1)
    with pytest.raises(PatternSyntaxError, match="non-negative integer"):
        SequenceLength(invalid_value(True))
    with pytest.raises(PatternSyntaxError, match="must be a tuple"):
        SequenceItems(invalid_value([1]))
    with pytest.raises(PatternSyntaxError, match="unsupported field constraint"):
        SequenceItems((invalid_value(object()),))
    with pytest.raises(PatternSyntaxError, match="unknown or unsupported node kind"):
        StructuralPattern(invalid_value(3), {})
    with pytest.raises(PatternSyntaxError, match="field names must be strings"):
        StructuralPattern("VarRef", {invalid_value(3): "x"})
    with pytest.raises(PatternSyntaxError, match="unsupported field"):
        StructuralPattern("VarRef", {"bogus": 1})
    with pytest.raises(PatternSyntaxError, match="unsupported field constraint"):
        StructuralPattern("VarRef", {"name": invalid_value(object())})
    with pytest.raises(PatternSyntaxError, match="non-finite"):
        StructuralPattern("VarRef", {"name": float("nan")})


_SUBMODULE_SOURCE = (
    '"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-06-19-12:00:00.000, name: Nested"\n'
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
    "SUBMODULES\n"
    "   Sub Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 2\n"
    "   LOCALVARIABLES\n"
    "      Deep: integer := 0;\n"
    "   ModuleDef\n"
    "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "   ENDDEF (*Sub*) ;\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ENDDEF (*BasePicture*);\n"
)


def test_nested_single_module_path_is_derived_from_ancestors() -> None:
    project = SattLineProject.from_programs({"Nested": _program("Nested", _SUBMODULE_SOURCE)})
    result = search_structural(project, '{"node": "Variable", "fields": {"name": "Deep"}}')
    assert result.count == 1
    assert result.matches[0].module_path == ("Nested", "Sub")
    assert result.matches[0].path
    assert search_structural(project, '{"node": "SingleModule"}').count == 1


def test_private_compiler_branches_and_fact_lookup_edge_cases() -> None:
    with pytest.raises(PatternSyntaxError, match="unsupported field constraint"):
        search_module._compile_constraint(invalid_value(object()), depth=0)
    with pytest.raises(PatternSyntaxError, match="pattern field names must be strings"):
        search_module._compile_pattern({"node": "VarRef", "fields": {invalid_value(1): "X"}}, depth=0)

    empty = search_module._UnitResolution(references={}, calls={})
    assert search_module._fact_lookup(Variable(name="V", datatype="integer"), empty) == (None, None, None, None)
    assert search_module._fact_lookup(VarRef("NoSpan"), empty) == (None, None, None, None)
    span = SourceSpan(0, 1, 1, 1)
    assert search_module._fact_lookup(VarRef("X", span=span), empty) == (None, None, None, None)
    assert search_module._fact_lookup(FuncCall(name="Abs", args=()), empty) == (None, None, None, None)
    assert search_module._fact_lookup(FuncCall(name="Abs", args=(), span=span), empty) == (None, None, None, None)

    program = _program("Main", _MAIN_SOURCE)
    instance = next(event.node for event in walk(program.code) if isinstance(event.node, ModuleTypeInstance))
    assert search_module._fact_lookup(instance, empty) == (None, None, None, None)
    header = dataclasses.replace(instance.header, declaration_span=None)
    without_span = ModuleTypeInstance(header=header, moduletype_name=instance.moduletype_name)
    assert search_module._fact_lookup(without_span, empty) == (None, None, None, None)
    assert isinstance(ModuleHeader(name="Other"), ModuleHeader)

    parent = VarRef("Parent")
    event = WalkEvent(node=VarRef("Child"), relation="", parents=(parent,))
    assert search_module._event_path(event, {id(parent): ("parent",)}) == ("parent",)


def test_resolution_index_skips_graphics_and_unspanned_facts() -> None:
    span = SourceSpan(0, 1, 1, 1)
    reference = ResolvedReference(
        owner="MAIN",
        program="Main",
        source="Main.s",
        file="Main.s",
        library=None,
        kind=SymbolKind.VARIABLE,
        text="X",
        state=None,
        line=1,
        column=1,
        length=1,
        module_path=("Main",),
        span=span,
        target_key=None,
        unresolved_reason=UnresolvedReason.NO_SELECTED_OWNER,
        origin=ReferenceOrigin.SOURCE,
    )
    no_span_reference = dataclasses.replace(reference, span=None)
    graphics_reference = dataclasses.replace(
        reference,
        origin=ReferenceOrigin.GRAPHICS,
        text="G",
    )
    call = ResolvedCall(
        owner="MAIN",
        program="Main",
        source="Main.s",
        file="Main.s",
        library=None,
        name="Abs",
        target=None,
        signature=None,
        call_kind=CallKind.UNKNOWN,
        line=1,
        column=1,
        length=3,
        module_path=("Main",),
        span=span,
        argument_facts=(),
        unresolved_reason=UnresolvedReason.UNKNOWN_RULE,
        origin=ReferenceOrigin.SOURCE,
    )
    no_span_call = dataclasses.replace(call, span=None)
    graphics_call = dataclasses.replace(call, origin=ReferenceOrigin.GRAPHICS, name="Gfx")

    class _FakeIndex:
        def references_for(self, _owner: str) -> tuple[ResolvedReference, ...]:
            return (no_span_reference, graphics_reference, reference)

        def calls_for(self, _owner: str) -> tuple[ResolvedCall, ...]:
            return (no_span_call, graphics_call, call)

    resolution = search_module._resolution_index(invalid_value(_FakeIndex()), "MAIN")
    assert [(key[0], key[1]) for key in resolution.references] == [(0, 1)]
    assert [(key[0], key[1]) for key in resolution.calls] == [(0, 1)]


def test_non_resolving_pattern_never_builds_index_or_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _project()

    def fail_index(_self: SattLineProject) -> object:
        raise AssertionError("non-resolving search must not build project.index")

    def fail_resolution(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("non-resolving search must not build resolution facts")

    monkeypatch.setattr(SattLineProject, "index", property(fail_index))
    monkeypatch.setattr(search_module, "_resolution_index", fail_resolution)
    assignment = search_structural(project, '{"node": "Assignment"}')
    assert assignment.count >= 1
    assert all(match.outcome is None and match.target is None for match in assignment.matches)
    assert search_structural(project, '{"node": "BasePicture"}').count == 2


def test_resolving_pattern_builds_only_needed_family_and_skips_no_match_units(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _project()
    recorded: list[tuple[str, bool, bool]] = []
    original = search_module._resolution_index

    def recording(
        index: search_module.ProjectIndex,
        owner: str,
        *,
        references: bool = True,
        calls: bool = True,
    ) -> search_module._UnitResolution:
        recorded.append((owner, references, calls))
        return original(index, owner, references=references, calls=calls)

    monkeypatch.setattr(search_module, "_resolution_index", recording)
    variables = search_structural(project, '{"node": "VarRef", "fields": {"name": "SpeedRef"}}')
    assert variables.count >= 1
    assert all(item[1:] == (True, False) for item in recorded)
    assert {item[0] for item in recorded} == {"MAIN"}

    recorded.clear()
    func_calls = search_structural(project, '{"node": "FuncCall", "fields": {"name": "Abs"}}')
    assert func_calls.count >= 1
    assert all(item[1:] == (False, True) for item in recorded)

    recorded.clear()
    empty = search_structural(project, '{"node": "VarRef", "fields": {"name": "NoSuchName"}}')
    assert empty.count == 0
    assert recorded == []


def test_no_resolve_skips_resolution_evidence_for_resolving_kinds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _project()

    def fail_resolution(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("resolve=False must not build resolution facts")

    monkeypatch.setattr(search_module, "_resolution_index", fail_resolution)
    var_ref = search_structural(
        project,
        _pattern('{"node": "VarRef", "fields": {"name": "SpeedRef"}}'),
        resolve=False,
    )
    assert var_ref.count >= 1
    for match in var_ref.matches:
        assert match.outcome is None
        assert match.target is None
        assert match.instance_path == ()
        assert match.evidence["resolution"] is None

    func_call = search_structural(project, _pattern('{"node": "FuncCall", "fields": {"name": "Abs"}}'), resolve=False)
    assert func_call.count >= 1
    assert all(match.evidence["resolution"] is None for match in func_call.matches)

    instance = search_structural(
        project,
        _pattern('{"node": "ModuleTypeInstance", "fields": {"moduletype_name": "Reader"}}'),
        resolve=False,
    )
    assert instance.count >= 1
    assert all(match.outcome is None for match in instance.matches)


def test_module_selector_accepts_module_type_name_and_rejects_unmatched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _project()
    pattern = '{"node": "FuncCall", "fields": {"name": "Abs"}}'
    full = search_structural(project, pattern, module="Main/TypeDef:Reader")
    assert full.count >= 1
    assert search_structural(project, pattern, module="Reader").matches == full.matches
    assert search_structural(project, pattern, module="TypeDef:Reader").matches == full.matches
    assert search_structural(project, pattern, module="Main/Reader").matches == full.matches
    assert search_structural(project, pattern, module="main/typedef:reader").matches == full.matches

    with pytest.raises(StructuralSearchError, match="module selector 'Missing' is not in the loaded graph"):
        search_structural(project, pattern, module="Missing")
    with pytest.raises(StructuralSearchError, match="not in the loaded graph"):
        search_structural(project, pattern, unit="Main", module="Other")

    no_match = search_structural(project, '{"node": "VarRef", "fields": {"name": "NoSuchName"}}', module="Reader")
    assert no_match.count == 0

    def fail_resolution(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("selector logic must not need resolution for a non-resolving pattern")

    monkeypatch.setattr(search_module, "_resolution_index", fail_resolution)
    base = search_structural(project, '{"node": "SingleModule"}', module="Reader", unit="Main")
    assert base.count == 0


def test_module_selector_uses_walked_paths_for_instance_and_mapping_source() -> None:
    project = _project()
    instance_pattern = _pattern('{"node": "ModuleTypeInstance", "fields": {"moduletype_name": "Reader"}}')
    source_pattern = _pattern('{"node": "VarRef", "fields": {"name": "A"}}')

    instance_resolved = search_structural(project, instance_pattern, module="Main/First", resolve=True)
    instance_unresolved = search_structural(project, instance_pattern, module="Main/First", resolve=False)
    assert instance_resolved.count == 1
    assert instance_unresolved.count == 1
    assert instance_resolved.matches[0].path == instance_unresolved.matches[0].path
    assert instance_resolved.matches[0].module_path == ("Main",)
    assert instance_resolved.matches[0].outcome is not None
    assert instance_resolved.matches[0].outcome.kind is OutcomeKind.RESOLVED
    assert instance_unresolved.matches[0].module_path == ("Main", "First")
    assert instance_unresolved.matches[0].outcome is None
    assert search_structural(project, instance_pattern, module="First", resolve=True).count == 1
    assert search_structural(project, instance_pattern, module="First", resolve=False).count == 1

    source_resolved = search_structural(project, source_pattern, module="Main/First", resolve=True)
    source_unresolved = search_structural(project, source_pattern, module="Main/First", resolve=False)
    assert source_resolved.count == 1
    assert source_unresolved.count == 1
    assert source_resolved.matches[0].path == source_unresolved.matches[0].path
    assert source_resolved.matches[0].module_path == ("Main",)
    assert source_resolved.matches[0].outcome is not None
    assert source_resolved.matches[0].outcome.kind is OutcomeKind.RESOLVED
    assert source_unresolved.matches[0].module_path == ("Main", "First")
    assert source_unresolved.matches[0].outcome is None
    assert search_structural(project, source_pattern, module="First", resolve=True).count == 1
    assert search_structural(project, source_pattern, module="First", resolve=False).count == 1


def test_unit_records_derive_from_programs_and_handle_owner_collisions() -> None:
    project = _project()
    records = search_module._unit_records(project)
    assert set(records) == {"MAIN", "OTHER"}
    main = records["MAIN"]
    assert main.program == "Main"
    assert main.owner == "MAIN"
    assert main.program_model is project.get("Main")
    assert search_module._record_for_program(records, "Other").owner == "OTHER"
    with pytest.raises(StructuralSearchError, match="not in the loaded graph"):
        search_module._record_for_program(records, "Missing")

    class _FakeProject:
        def programs(self) -> Mapping[str, SattLineProgram]:
            return {
                "a": _program("Main", _OTHER_SOURCE),
                "b": _program("MAIN", _OTHER_SOURCE),
            }

    collided = search_module._unit_records(invalid_value(_FakeProject()))
    assert set(collided) == {"MAIN", "MAIN\x00b"}


def test_resolution_index_family_flags_skip_unrequested_facts() -> None:
    calls: list[str] = []

    class _FakeIndex:
        def references_for(self, _owner: str) -> tuple[ResolvedReference, ...]:
            calls.append("references")
            return ()

        def calls_for(self, _owner: str) -> tuple[ResolvedCall, ...]:
            calls.append("calls")
            return ()

    only_references = search_module._resolution_index(invalid_value(_FakeIndex()), "MAIN", references=True, calls=False)
    assert only_references.references == {}
    assert only_references.calls == {}
    assert calls == ["references"]

    calls.clear()
    only_calls = search_module._resolution_index(invalid_value(_FakeIndex()), "MAIN", references=False, calls=True)
    assert only_calls.references == {}
    assert only_calls.calls == {}
    assert calls == ["calls"]


def test_structural_node_catalog_lists_nodes_and_fields() -> None:
    catalog = structural_node_catalog()
    assert list(catalog) == sorted(catalog)
    assert "FuncCall" in catalog
    assert {"name", "args"} <= set(catalog["FuncCall"])
    assert catalog["FuncCall"] == tuple(sorted(catalog["FuncCall"]))
    assert "name" in catalog["VarRef"]


def test_match_text_and_evidence_cover_unspanned_and_span_fields() -> None:
    project = _project()
    root = search_structural(project, _pattern('{"node": "BasePicture"}'))
    assert root.count >= 1
    match = root.matches[0]
    assert match.span is None or isinstance(match.span, SourceSpan)
    assert "path=" in match.to_text()
    json_row = match.to_json()
    assert "evidence" in json_row
    assert json_row["outcome"] is None
    assert _obj(match.evidence["node"])["kind"] == "BasePicture"

    # An unresolved reference still carries a reference fact in its evidence.
    unresolved = search_structural(
        project,
        _pattern('{"node": "VarRef", "fields": {"name": "MissingVar"}}'),
    ).matches[0]
    assert "outcome=unresolved/no_selected_owner" in unresolved.to_text()


def test_node_loading_rejects_non_type_and_non_dataclass() -> None:
    with pytest.raises(TypeError, match="has no class"):
        search_module._node_class("NotAClass")
    with pytest.raises(TypeError, match="expected a dataclass"):
        search_module._node_fields_for(1)
    with pytest.raises(TypeError, match="expected a dataclass"):
        search_module._node_fields_for(object)


def test_node_span_and_name_handle_absent_or_non_matching_values() -> None:
    assert search_module._node_span(Variable(name="V", datatype="integer")) is None
    reference = VarRef(name="V")
    assert search_module._node_span(reference) is None
    assert search_module._node_name(reference) == "V"
    assert search_module._node_name(Variable(name=invalid_value(None), datatype="integer")) is None
    project = _project()
    program = project.get("Main")
    instance = next(event.node for event in walk(program.code) if isinstance(event.node, ModuleTypeInstance))
    assert search_module._node_name(dataclasses.replace(instance, moduletype_name=invalid_value(None))) is None


def test_deeply_nested_json_payload_is_refused_as_pattern_syntax_error() -> None:
    nested_json = "[" * 10000 + "0" + "]" * 10000
    with pytest.raises(PatternSyntaxError):
        parse_structural_pattern(nested_json)


def test_json_decoder_recursion_error_is_a_pattern_syntax_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def raise_recursion(*args: object, **kwargs: object) -> object:
        del args, kwargs
        raise RecursionError("decoder nesting")

    monkeypatch.setattr(search_module.json, "loads", raise_recursion)
    with pytest.raises(PatternSyntaxError, match="nesting is too deep"):
        parse_structural_pattern('{"node": "VarRef"}')
