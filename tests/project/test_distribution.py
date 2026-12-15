"""Distribution companion parsing (``project/distribution.py``)."""

from __future__ import annotations

import pickle
from pathlib import Path

import pytest

from sattline_parser.project import (
    DistributionData,
    DistributionDownloadSetting,
    DistributionFactKind,
    DistributionGroup,
    DistributionParseError,
    DistributionScalar,
    DistributionSectionKind,
    DistributionTarget,
    DistributionTargetRole,
    DistributionVersionFamily,
    LoadMode,
    parse_distribution_file,
    parse_distribution_syntax,
    parse_distribution_text,
    resolve_distribution_companion_path,
)

_EMPTY = """\
DistributionData
 ( Version "Distributiondata version 1.0" )
SourceCodeSystems
 (  )
ExecutingSystems
 (  )
"""

_ONE_CONTROLLER = """\
DistributionData
 ( Version "Distributiondata version 1.0" )
SourceCodeSystems
 (  )
ExecutingSystems
 ( Controller
    ( Name "172.18.0.1"
      Download ShortStopReconfig ) )
"""

_OP_STATION = """\
DistributionData
 ( Version "Distributiondata version 1.0" )
SourceCodeSystems
 (  )
ExecutingSystems
 ( OpStation
    ( Name "172.18.0.2"
      Download ShortStopReconfig ) )
"""

_TWO_TARGETS = """\
DistributionData
 ( Version "Distributiondata version 1.0" )
SourceCodeSystems
 (  )
ExecutingSystems
 ( Controller
    ( Name "172.18.0.1"
      Download ShortStopReconfig )
   Controller
    ( Name "172.18.0.3"
      Download LowMemReconfig ) )
"""

_SOURCE_ONLY = """\
DistributionData
 ( Version "Distributiondata version 1.0" )
SourceCodeSystems
 ( Controller
    ( Name "172.18.0.9"
      Download ShortStopReconfig ) )
ExecutingSystems
 (  )
"""


def test_empty_executing_systems_is_false() -> None:
    distribution = parse_distribution_text(_EMPTY)
    assert distribution.version == "Distributiondata version 1.0"
    assert distribution.source_code_systems == ()
    assert distribution.executing_systems == ()
    assert distribution.has_executing_system is False


def test_one_controller_target() -> None:
    distribution = parse_distribution_text(_ONE_CONTROLLER)
    assert distribution.has_executing_system is True
    target = distribution.executing_systems[0]
    assert (target.kind, target.name, target.download) == ("Controller", "172.18.0.1", "ShortStopReconfig")
    assert target.attributes == (("Download", "ShortStopReconfig"),)


def test_operator_station_target() -> None:
    distribution = parse_distribution_text(_OP_STATION)
    target = distribution.executing_systems[0]
    assert target.kind == "OpStation"
    assert target.name == "172.18.0.2"


def test_target_without_download_has_no_download_value() -> None:
    text = 'DistributionData ( Version "v" ) SourceCodeSystems ( ) ExecutingSystems ( Controller ( Name "a" ) )'
    target = parse_distribution_text(text).executing_systems[0]
    assert target.attributes == ()
    assert target.download is None


def test_multiple_targets_keep_file_order() -> None:
    distribution = parse_distribution_text(_TWO_TARGETS)
    assert [target.name for target in distribution.executing_systems] == ["172.18.0.1", "172.18.0.3"]
    assert [target.download for target in distribution.executing_systems] == ["ShortStopReconfig", "LowMemReconfig"]


def test_source_code_systems_do_not_count_as_executing() -> None:
    distribution = parse_distribution_text(_SOURCE_ONLY)
    assert [target.name for target in distribution.source_code_systems] == ["172.18.0.9"]
    assert distribution.executing_systems == ()
    assert distribution.has_executing_system is False


def test_section_and_key_case_is_folded() -> None:
    text = _ONE_CONTROLLER.replace("ExecutingSystems", "EXECUTINGSYSTEMS").replace("Download", "DOWNLOAD")
    distribution = parse_distribution_text(text)
    assert distribution.has_executing_system is True
    assert distribution.executing_systems[0].download == "ShortStopReconfig"


def test_doubled_quote_is_an_escaped_quote() -> None:
    text = _ONE_CONTROLLER.replace('"172.18.0.1"', '"172.18""0.1"')
    distribution = parse_distribution_text(text)
    assert distribution.executing_systems[0].name == '172.18"0.1'


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "missing 'DistributionData' section"),
        ('DistributionData ( Version "v" )', "missing 'SourceCodeSystems' section"),
        ("DistributionData ( ) SourceCodeSystems ( ) ExecutingSystems ( )", "exactly one Version"),
        (
            'DistributionData ( Version "v" Other "x" ) SourceCodeSystems ( ) ExecutingSystems ( )',
            "unknown DistributionData key 'Other'",
        ),
        (
            'DistributionData ( Version "v" ) SourceCodeSystems ( ) '
            "ExecutingSystems ( Controller ( Download ShortStopReconfig ) )",
            "has no Name",
        ),
        (
            'DistributionData ( Version "v" ) SourceCodeSystems ( ) '
            'ExecutingSystems ( Controller ( Name "a" Download ShortStopReconfig Download LowMemReconfig ) )',
            "repeats key 'Download'",
        ),
        (
            'DistributionData ( Version ( "v" ) ) SourceCodeSystems ( ) ExecutingSystems ( )',
            "expected a key",
        ),
        (
            'DistributionData ( "v" ) SourceCodeSystems ( ) ExecutingSystems ( )',
            "expected a key",
        ),
        (
            'DistributionData ( Version Foo ( "bar" ) ) SourceCodeSystems ( ) ExecutingSystems ( )',
            "must have one scalar value",
        ),
        (
            'DistributionData ( Version "v" Dangling ) SourceCodeSystems ( ) ExecutingSystems ( )',
            "has no value",
        ),
        (
            'DistributionData ( Version "v" ) SourceCodeSystems ( ) '
            'ExecutingSystems ( Controller ( Name "a" Download ) )',
            "has no value",
        ),
        (
            'DistributionData ( Version "v" ) SourceCodeSystems ( ) ExecutingSystems ( Controller )',
            "expected a system group",
        ),
        (
            'DistributionData ( Version "" ) SourceCodeSystems ( ) ExecutingSystems ( ) )',
            "unmatched ')'",
        ),
        (
            'DistributionData ( Version "v" ) SourceCodeSystems ( ) "junk"',
            "expected a group name",
        ),
        (
            'DistributionData ( Version "v" ) SourceCodeSystems ( ) ExecutingSystems',
            "expected '(' after",
        ),
        (
            'DistributionData ( Version "v" ) SourceCodeSystems ( ) ExecutingSystems (',
            "missing ')' for an open group",
        ),
        (
            'DistributionData ( Version "v" Version "w" ) SourceCodeSystems ( ) ExecutingSystems ( )',
            "exactly one Version",
        ),
        ('DistributionData ( Version "v )', "unterminated string"),
    ],
)
def test_malformed_companions_raise(text: str, message: str) -> None:
    with pytest.raises(DistributionParseError) as caught:
        parse_distribution_text(text)
    assert message.lower() in str(caught.value).lower()


def test_error_carries_a_position() -> None:
    with pytest.raises(DistributionParseError) as caught:
        parse_distribution_text('DistributionData\n ( Version "v" )\nSourceCodeSystems\n ( )\n')
    assert caught.value.line >= 1
    assert caught.value.column >= 1


def test_parse_distribution_file_missing_path_raises_oserror(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        parse_distribution_file(tmp_path / "Absent.q")


def test_deep_nesting_is_a_structured_error() -> None:
    text = "A ( " * 200 + ")" * 200
    with pytest.raises(DistributionParseError) as caught:
        parse_distribution_text(text)
    assert "nesting is deeper" in str(caught.value)


def test_parse_distribution_file_reads_cp1252(tmp_path: Path) -> None:
    path = tmp_path / "Main.q"
    path.write_bytes(_ONE_CONTROLLER.replace("172.18.0.1", "172.18.0.\u00e6").encode("cp1252"))
    distribution = parse_distribution_file(path)
    assert distribution.executing_systems[0].name == "172.18.0.\u00e6"


def test_resolve_companion_for_official_code(tmp_path: Path) -> None:
    code = tmp_path / "Main.x"
    code.write_text("", encoding="utf-8")
    (tmp_path / "Main.q").write_text(_EMPTY, encoding="utf-8")
    assert resolve_distribution_companion_path(code, mode=LoadMode.OFFICIAL) == tmp_path / "Main.q"


def test_resolve_companion_for_draft_code_prefers_p(tmp_path: Path) -> None:
    code = tmp_path / "Main.s"
    code.write_text("", encoding="utf-8")
    (tmp_path / "Main.p").write_text(_EMPTY, encoding="utf-8")
    (tmp_path / "Main.q").write_text(_EMPTY, encoding="utf-8")
    assert resolve_distribution_companion_path(code, mode=LoadMode.DRAFT) == tmp_path / "Main.p"


def test_resolve_companion_for_draft_code_ignores_official_q(tmp_path: Path) -> None:
    code = tmp_path / "Main.s"
    code.write_text("", encoding="utf-8")
    (tmp_path / "Main.q").write_text(_EMPTY, encoding="utf-8")
    assert resolve_distribution_companion_path(code, mode=LoadMode.DRAFT) is None


def test_resolve_companion_absent(tmp_path: Path) -> None:
    code = tmp_path / "Main.x"
    code.write_text("", encoding="utf-8")
    assert resolve_distribution_companion_path(code, mode=LoadMode.OFFICIAL) is None


def test_resolve_companion_for_a_companion_input_is_itself(tmp_path: Path) -> None:
    path = tmp_path / "Main.q"
    path.write_text(_EMPTY, encoding="utf-8")
    assert resolve_distribution_companion_path(path, mode=LoadMode.DRAFT) == path


def test_parse_error_survives_pickling() -> None:
    error = DistributionParseError("missing 'ExecutingSystems' section", line=4, column=2)

    restored = pickle.loads(pickle.dumps(error))

    assert restored.line == 4
    assert restored.column == 2
    assert str(restored) == str(error)


def test_parse_distribution_file_rejects_an_oversize_companion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A companion is a small config blob; a huge one is a parse error, not a read."""
    path = tmp_path / "Main.p"
    path.write_text(_EMPTY, encoding="utf-8")
    monkeypatch.setattr("sattline_parser.project.distribution.MAX_DISTRIBUTION_COMPANION_BYTES", 4)

    with pytest.raises(DistributionParseError, match="byte limit"):
        parse_distribution_file(path)


def _header_body(
    *,
    version: str = "Distributiondata version 1.0",
    source: str = "",
    executing: str = "",
    extra: str = "",
) -> str:
    return (
        f'DistributionData ( Version "{version}" ) '
        f"SourceCodeSystems ( {source} ) ExecutingSystems ( {executing} ) {extra}"
    )


def test_unknown_sections_are_preserved_with_a_fact() -> None:
    text = _header_body(extra='ArchiveSystems ( Controller ( Name "a" ) Extra ( Value 1 ) )')
    distribution = parse_distribution_text(text)

    assert [section.name for section in distribution.sections] == [
        "DistributionData",
        "SourceCodeSystems",
        "ExecutingSystems",
        "ArchiveSystems",
    ]
    unknown = distribution.unknown_sections[0]
    assert unknown.kind is DistributionSectionKind.UNKNOWN
    first_item = unknown.items[0]
    assert isinstance(first_item, DistributionGroup)
    assert first_item.name == "Controller"
    assert [fact.kind for fact in distribution.facts] == [DistributionFactKind.UNRECOGNISED_SECTION]
    assert "ArchiveSystems" in distribution.messages[0].message


def test_repeated_sections_and_repeated_content_are_preserved() -> None:
    text = (
        'DistributionData ( Version "Distributiondata version 1.0" ) '
        'SourceCodeSystems ( System ( Name "one" ) ) '
        'SourceCodeSystems ( System ( Name "two" ) ) '
        'ExecutingSystems ( Controller ( Name "c1" ) ) '
        'ExecutingSystems ( OpStation ( Name "s1" ) ) '
        'DistributionData ( Version "Distributiondata version 1.0" )'
    )
    distribution = parse_distribution_text(text)

    assert distribution.version == "Distributiondata version 1.0"
    assert distribution.versions == ("Distributiondata version 1.0", "Distributiondata version 1.0")
    assert [target.name for target in distribution.source_code_systems] == ["one", "two"]
    assert [target.name for target in distribution.executing_systems] == ["c1", "s1"]
    assert len(distribution.source_code_system_sections) == 2
    assert len(distribution.executing_system_sections) == 2
    assert len(distribution.sections) == 6
    kinds = [fact.kind for fact in distribution.facts]
    assert kinds.count(DistributionFactKind.DUPLICATE_SECTION) == 3


def test_recognised_source_and_executing_kinds_are_typed() -> None:
    text = _header_body(
        source='Owner ( Name "o" ) System ( Name "sys" )',
        executing='Controller ( Name "c" ) OpStation ( Name "s" )',
    )
    distribution = parse_distribution_text(text)

    assert [target.role for target in distribution.source_code_systems] == [
        DistributionTargetRole.SOURCE_CODE,
        DistributionTargetRole.SOURCE_CODE,
    ]
    assert [target.recognised_kind.value for target in distribution.source_code_systems if target.recognised_kind] == [
        "Owner",
        "System",
    ]
    assert [target.recognised_kind.value for target in distribution.executing_systems if target.recognised_kind] == [
        "Controller",
        "OpStation",
    ]


def test_unrecognised_kind_keeps_keyword_and_reports_fact_without_inventing_download() -> None:
    text = _header_body(
        source='UnknownSource ( Name "u" )',
        executing='Watcher ( Name "w" Download ShortStopReconfig )',
    )
    distribution = parse_distribution_text(text)

    source_target = distribution.source_code_systems[0]
    executing_target = distribution.executing_systems[0]
    assert source_target.kind == "UnknownSource"
    assert source_target.recognised_kind is None
    assert executing_target.kind == "Watcher"
    assert executing_target.recognised_kind is None
    assert executing_target.written_download == "ShortStopReconfig"
    assert executing_target.effective_download is None
    assert executing_target.effective_download_setting is None
    kinds = [fact.kind for fact in distribution.facts]
    assert kinds.count(DistributionFactKind.UNRECOGNISED_KIND) == 2


def test_all_owner_declarations_are_preserved_and_multiple_owners_are_an_ambiguity_fact() -> None:
    text = _header_body(source='Owner ( Name "first" ) System ( Name "sys" ) Owner ( Name "second" )')
    distribution = parse_distribution_text(text)

    assert [owner.name for owner in distribution.owner_declarations] == ["first", "second"]
    assert distribution.owner_names == ("first", "second")
    assert distribution.owners == distribution.owner_declarations
    assert distribution.has_multiple_owners is True
    [ambiguity] = distribution.ambiguities
    assert ambiguity.kind is DistributionFactKind.MULTIPLE_OWNERS
    assert "first" in ambiguity.message and "second" in ambiguity.message
    assert not any(fact.kind is DistributionFactKind.UNRECOGNISED_KIND for fact in distribution.facts)


def test_system_name_limit_is_thirty_two_encoded_bytes() -> None:
    exactly = "x" * 32
    over = "x" * 33
    text = _header_body(
        source=f'System ( Name "{exactly}" )',
        executing=f'Controller ( Name "{over}" )',
    )
    distribution = parse_distribution_text(text)

    source = distribution.source_code_systems[0]
    executing = distribution.executing_systems[0]
    assert source.name == exactly
    assert source.name_byte_length == 32
    assert source.name_within_limit is True
    assert executing.name == over
    assert executing.name_byte_length == 33
    assert executing.name_within_limit is False
    [fact] = [fact for fact in distribution.facts if fact.kind is DistributionFactKind.SYSTEM_NAME_TOO_LONG]
    assert fact.target == over
    assert "33 bytes" in fact.message


def test_named_download_settings_map_by_target_kind() -> None:
    text = _header_body(
        executing=(
            'Controller ( Name "c1" Download ShortStopReconfig ) '
            'Controller ( Name "c2" Download NoDownload_ShortStop ) '
            'Controller ( Name "c3" Download NoDownload_LowMem ) '
            'OpStation ( Name "s1" Download NoDownload_ShortStop ) '
            'OpStation ( Name "s2" Download NoDownload_LowMem ) '
            'OpStation ( Name "s3" Download InitDownload )'
        )
    )
    targets = {target.name: target for target in parse_distribution_text(text).executing_systems}

    assert targets["c1"].effective_download == "ShortStopReconfig"
    assert targets["c2"].effective_download == "NoDownload_ShortStop"
    assert targets["c3"].effective_download == "NoDownload_ShortStop"
    assert targets["s1"].effective_download == "NoDownload_LowMem"
    assert targets["s2"].effective_download == "NoDownload_LowMem"
    assert targets["s3"].effective_download == "InitDownload"
    assert targets["s1"].written_download == "NoDownload_ShortStop"
    assert targets["s1"].effective_download_setting is DistributionDownloadSetting.NO_DOWNLOAD_LOW_MEM


def test_omitted_download_starts_at_no_download_short_stop_while_staying_absent() -> None:
    text = _header_body(executing='Controller ( Name "c" ) OpStation ( Name "s" )')
    distribution = parse_distribution_text(text)

    for target in distribution.executing_systems:
        assert target.written_download is None
        assert target.download_present is False
        assert target.download_defaulted is True
        assert target.effective_download == "NoDownload_ShortStop"
        assert target.effective_download_setting is DistributionDownloadSetting.NO_DOWNLOAD_SHORT_STOP
    assert distribution.executing_systems[0].download is None


def test_boolean_version_family_maps_values_per_target_kind() -> None:
    text = _header_body(
        version="Distributiondata version 2.0",
        executing=(
            'Controller ( Name "c1" Download TRUE ) '
            'Controller ( Name "c2" Download FALSE ) '
            'OpStation ( Name "s1" Download true ) '
            'OpStation ( Name "s2" Download false )'
        ),
    )
    distribution = parse_distribution_text(text)

    assert distribution.version_family is DistributionVersionFamily.BOOLEAN
    targets = {target.name: target for target in distribution.executing_systems}
    assert targets["c1"].effective_download is True
    assert targets["c1"].effective_download_setting is DistributionDownloadSetting.SHORT_STOP_RECONFIG
    assert targets["c2"].effective_download is False
    assert targets["c2"].effective_download_setting is DistributionDownloadSetting.NO_DOWNLOAD_SHORT_STOP
    assert targets["s1"].effective_download is True
    assert targets["s2"].effective_download is False
    assert targets["s2"].effective_download_setting is DistributionDownloadSetting.NO_DOWNLOAD_LOW_MEM
    assert targets["s1"].written_download == "true"


def test_explicit_version_family_overrides_header_inference_and_exact_version_is_preserved() -> None:
    version = "Workstation release 2026.7"
    text = _header_body(version=version, executing='Controller ( Name "c" Download TRUE )')

    inferred = parse_distribution_text(text)
    explicit = parse_distribution_text(text, version_family=DistributionVersionFamily.BOOLEAN)

    assert inferred.version == version
    assert inferred.version_family is DistributionVersionFamily.UNKNOWN
    assert inferred.executing_systems[0].effective_download is None
    assert DistributionFactKind.UNKNOWN_VERSION_FAMILY in [fact.kind for fact in inferred.facts]
    assert explicit.version == version
    assert explicit.version_family is DistributionVersionFamily.BOOLEAN
    assert explicit.executing_systems[0].effective_download is True


def test_unknown_version_family_preserves_omitted_download_without_effective_value() -> None:
    text = _header_body(version="Workstation release 2026.7", executing='Controller ( Name "c" )')
    distribution = parse_distribution_text(text)

    target = distribution.executing_systems[0]
    assert target.written_download is None
    assert target.download_present is False
    assert target.download_defaulted is False
    assert target.effective_download is None
    assert target.effective_download_setting is None
    assert DistributionFactKind.UNKNOWN_VERSION_FAMILY in [fact.kind for fact in distribution.facts]


def test_unknown_download_value_preserves_written_and_reports_fact() -> None:
    text = _header_body(executing='Controller ( Name "c" Download Surprise )')
    distribution = parse_distribution_text(text)

    target = distribution.executing_systems[0]
    assert target.written_download == "Surprise"
    assert target.effective_download is None
    assert target.download_defaulted is False
    assert [fact.kind for fact in distribution.facts] == [DistributionFactKind.UNKNOWN_DOWNLOAD_VALUE]


def test_syntax_parse_preserves_groups_without_consistency_analysis() -> None:
    groups = parse_distribution_syntax('Unknown ( A "b" ) Data ( Version "v" )')

    assert [group.name for group in groups] == ["Unknown", "Data"]
    first_a, first_b = groups[0].items
    assert isinstance(first_a, DistributionScalar)
    assert isinstance(first_b, DistributionScalar)
    assert first_a.text == "A"
    assert first_b.text == "b"


def test_unknown_major_version_is_unknown_family() -> None:
    distribution = parse_distribution_text(_header_body(version="Distributiondata version 3.0"))

    assert distribution.version_family is DistributionVersionFamily.UNKNOWN
    assert distribution.version == "Distributiondata version 3.0"


def test_version_family_accepts_string_aliases_and_rejects_unknown_names() -> None:
    text = _header_body(version="custom", executing='Controller ( Name "c" Download TRUE )')

    assert parse_distribution_text(text, version_family="boolean").executing_systems[0].effective_download is True
    assert (
        parse_distribution_text(text, version_family="version-1").version_family
        is DistributionVersionFamily.NAMED_SETTINGS
    )
    with pytest.raises(ValueError, match="unknown distribution version family"):
        parse_distribution_text(text, version_family="future")


def test_unknown_boolean_download_value_reports_fact() -> None:
    distribution = parse_distribution_text(
        _header_body(
            version="Distributiondata version 2.0",
            executing='OpStation ( Name "s" Download maybe )',
        )
    )

    target = distribution.executing_systems[0]
    assert target.written_download == "maybe"
    assert target.effective_download is None
    assert [fact.kind for fact in distribution.facts] == [DistributionFactKind.UNKNOWN_DOWNLOAD_VALUE]


def test_system_name_length_counts_utf8_when_not_cp1252() -> None:
    name = "\u03a9" * 11
    distribution = parse_distribution_text(_header_body(source=f'System ( Name "{name}" )'))

    target = distribution.source_code_systems[0]
    assert target.name == name
    assert target.name_byte_length == 22
    assert target.name_within_limit is True


def test_section_properties_and_unknown_role_targets_are_exposed() -> None:
    distribution = parse_distribution_text(_header_body(source='Owner ( Name "o" )'))
    source_section = distribution.source_code_system_sections[0]

    assert source_section.name == "SourceCodeSystems"
    assert source_section.line == 1
    assert source_section.column > 0
    assert source_section.items
    assert DistributionTarget(kind="Controller", name="x").recognised_kind is None
    assert DistributionData(version="exact").versions == ("exact",)
