"""Tests for the declared dependency model and lookup order."""

from __future__ import annotations

from pathlib import Path

from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.project import (
    DependencyDeclarations,
    DependencyEntry,
    SidecarState,
    parse_dependency_text,
    read_dependency_declarations,
    read_dependency_names,
)
from sattline_parser.project.plan import ResolvedArtifact


def test_parse_preserves_raw_text_span_and_normalization_facts() -> None:
    declarations = parse_dependency_text("  LibA  \n\n\tLibB\t\n")

    first, second = declarations.entries
    assert first.text == "  LibA  "
    assert first.span == SourceSpan(start=2, end=6, line=1, column=3)
    assert (first.line, first.column) == (1, 3)
    assert first.logical_name == "LibA"
    assert first.spelling == "LibA"
    assert first.raw_line == "  LibA  "
    assert first.effective_name == "LibA"
    assert first.delivered_name == "LibA"
    assert first.folded_name == "LIBA"
    assert first.trimmed is True
    assert first.truncated is False
    assert first.duplicate is False
    assert first.path_prefix is None
    assert first.problem is None

    assert second.text == "\tLibB\t"
    assert second.span == SourceSpan(start=11, end=15, line=3, column=2)
    assert second.logical_name == "LibB"
    assert second.effective_name == "LibB"
    assert second.delivered_name == "LibB"
    assert second.folded_name == "LIBB"
    assert second.trimmed is True
    assert second.truncated is False
    assert second.duplicate is False
    assert second.path_prefix is None
    assert second.problem is None


def test_parse_spans_include_line_terminators_for_later_offsets() -> None:
    declarations = parse_dependency_text("Alpha\r\nBeta\r\n")

    first, second = declarations.entries
    assert first.text == "Alpha"
    assert first.span == SourceSpan(start=0, end=5, line=1, column=1)
    assert second.text == "Beta"
    assert second.span == SourceSpan(start=7, end=11, line=2, column=1)


def test_parse_ignores_blank_and_space_only_lines() -> None:
    declarations = parse_dependency_text("\n   \n\t\nShop\n\n")

    assert [entry.text for entry in declarations.entries] == ["Shop"]
    assert declarations.entries[0].span == SourceSpan(start=7, end=11, line=4, column=1)
    assert declarations.entries[0].trimmed is False


def test_path_prefix_extraction_keeps_original_and_logical_names() -> None:
    declarations = parse_dependency_text(
        "\n".join(
            [
                "C:\\Libraries\\PathLib",
                "Folder/Other/UnixLib",
                "\\\\server\\share\\UncLib",
                "%LIBS%\\EnvLib",
                "%libs%PrefixLib",
                "C:DriveLib",
                "PlainLib",
            ]
        )
    )

    by_logical = {entry.logical_name: entry for entry in declarations.entries}
    assert by_logical["PathLib"].text == "C:\\Libraries\\PathLib"
    assert by_logical["PathLib"].path_prefix == "C:\\Libraries\\"
    assert by_logical["UnixLib"].text == "Folder/Other/UnixLib"
    assert by_logical["UnixLib"].path_prefix == "Folder/Other/"
    assert by_logical["UncLib"].text == "\\\\server\\share\\UncLib"
    assert by_logical["UncLib"].path_prefix == "\\\\server\\share\\"
    assert by_logical["EnvLib"].text == "%LIBS%\\EnvLib"
    assert by_logical["EnvLib"].path_prefix == "%LIBS%\\"
    assert by_logical["PrefixLib"].text == "%libs%PrefixLib"
    assert by_logical["PrefixLib"].path_prefix == "%libs%"
    assert by_logical["DriveLib"].text == "C:DriveLib"
    assert by_logical["DriveLib"].path_prefix == "C:"
    assert by_logical["PlainLib"].text == "PlainLib"
    assert by_logical["PlainLib"].path_prefix is None
    assert all(entry.effective_name == entry.logical_name for entry in declarations.entries)
    assert all(entry.delivered_name == entry.logical_name for entry in declarations.entries)


def test_unrecognised_separators_are_not_guessed() -> None:
    declarations = parse_dependency_text("Lib;Other\nLib|Other\nLib>Other\n")

    for entry in declarations.entries:
        assert entry.path_prefix is None
        assert entry.logical_name == entry.text
        assert entry.effective_name == entry.text
        assert entry.delivered_name == entry.text
        assert entry.is_unsafe is True
        assert entry.problem is not None


def test_over_100_byte_name_truncates_delivered_name_and_preserves_original() -> None:
    long_name = "A" * 105
    declarations = parse_dependency_text(f"{long_name}\n")

    entry = declarations.entries[0]
    assert entry.text == long_name
    assert entry.logical_name == long_name
    assert entry.effective_name == long_name
    assert entry.delivered_name == "A" * 100
    assert len(entry.delivered_name.encode("cp1252")) == 100
    assert entry.folded_name == "A" * 100
    assert entry.truncated is True
    assert entry.is_truncated is True
    assert entry.is_overlong is False
    assert entry.is_unsafe is False
    assert entry.problem is None
    assert declarations.effective_names == ("A" * 100,)
    assert declarations.lookup_names == ("A" * 100,)


def test_exactly_100_bytes_is_not_truncated() -> None:
    name = "B" * 100
    entry = parse_dependency_text(f"{name}\n").entries[0]

    assert entry.delivered_name == name
    assert entry.truncated is False
    assert entry.is_truncated is False


def test_duplicate_detection_uses_the_folded_delivered_name() -> None:
    declarations = parse_dependency_text(f"{'A' * 100}B\n{'A' * 100}C\n")

    first, second = declarations.entries
    assert first.truncated is True
    assert second.truncated is True
    assert first.delivered_name == "A" * 100
    assert second.delivered_name == "A" * 100
    assert first.folded_name == second.folded_name
    assert [first.duplicate, second.duplicate] == [False, True]
    assert declarations.effective_names == ("A" * 100,)
    assert declarations.lookup_names == ("A" * 100,)


def test_parse_marks_every_later_duplicate_and_keeps_the_first_position() -> None:
    declarations = parse_dependency_text("Alpha\nbeta\nALPHA\nBeta\nGamma\n")

    assert declarations.spellings == ("Alpha", "beta", "ALPHA", "Beta", "Gamma")
    assert [entry.duplicate for entry in declarations.entries] == [False, False, True, True, False]
    assert [entry.folded_name for entry in declarations.entries] == [
        "ALPHA",
        "BETA",
        "ALPHA",
        "BETA",
        "GAMMA",
    ]
    assert declarations.effective_names == ("Alpha", "beta", "Gamma")
    assert [entry.line for entry in declarations.effective] == [1, 2, 5]
    assert declarations.lookup_names == ("Gamma", "beta", "Alpha")
    assert [entry.logical_name for entry in declarations.lookup_order] == ["Gamma", "beta", "Alpha"]


def test_earlier_duplicate_does_not_move_when_repeated() -> None:
    declarations = parse_dependency_text("Alpha\nbeta\nALPHA\n")

    assert [entry.duplicate for entry in declarations.entries] == [False, False, True]
    assert [entry.logical_name for entry in declarations.effective] == ["Alpha", "beta"]
    assert [entry.logical_name for entry in declarations.lookup_order] == ["beta", "Alpha"]


def test_language_folding_keeps_sharp_s_spellings_distinct() -> None:
    declarations = parse_dependency_text("Straße\nSTRASSE\nstraße\n")

    assert declarations.spellings == ("Straße", "STRASSE", "straße")
    assert [entry.folded_name for entry in declarations.entries] == ["STRAßE", "STRASSE", "STRAßE"]
    assert [entry.duplicate for entry in declarations.entries] == [False, False, True]
    assert declarations.effective_names == ("Straße", "STRASSE")
    assert declarations.lookup_names == ("STRASSE", "Straße")


def test_entry_for_matches_under_the_language_fold_table() -> None:
    declarations = parse_dependency_text("Straße\nSTRASSE\n")

    sharp = declarations.entry_for("STRAßE")
    upper = declarations.entry_for("strasse")

    assert sharp is not None
    assert sharp.logical_name == "Straße"
    assert upper is not None
    assert upper.logical_name == "STRASSE"
    assert declarations.entry_for("missing") is None
    assert DependencyDeclarations.from_names(("LibA", "LibB")).entry_for("LIBA") == DependencyEntry(
        text="LibA",
        span=SourceSpan(start=0, end=4, line=1, column=1),
        logical_name="LibA",
        effective_name="LibA",
        delivered_name="LibA",
        folded_name="LIBA",
        duplicate=False,
        trimmed=False,
        truncated=False,
        path_prefix=None,
        problem=None,
    )


def test_empty_declarations_have_no_entries_or_lookup_names() -> None:
    for declarations in (DependencyDeclarations.empty(), DependencyDeclarations.from_text(" \n\t\n")):
        assert declarations.entries == ()
        assert declarations.spellings == ()
        assert declarations.effective == ()
        assert declarations.effective_names == ()
        assert declarations.lookup_order == ()
        assert declarations.lookup_names == ()
        assert declarations.entry_for("Lib") is None


def test_from_text_matches_parse_dependency_text() -> None:
    declarations = DependencyDeclarations.from_text("First\nLast\n")

    assert declarations == parse_dependency_text("First\nLast\n")
    assert declarations.lookup_names == ("Last", "First")


def test_from_names_uses_one_line_per_name_with_duplicates() -> None:
    declarations = DependencyDeclarations.from_names(("LibA", "liba", "Path/LibC"))

    assert declarations.spellings == ("LibA", "liba", "LibC")
    assert [entry.line for entry in declarations.entries] == [1, 2, 3]
    assert [entry.column for entry in declarations.entries] == [1, 1, 1]
    assert [entry.text for entry in declarations.entries] == ["LibA", "liba", "Path/LibC"]
    assert [entry.trimmed for entry in declarations.entries] == [False, False, False]
    assert [entry.duplicate for entry in declarations.entries] == [False, True, False]
    assert declarations.entries[2].path_prefix == "Path/"
    assert declarations.effective_names == ("LibA", "LibC")
    assert declarations.lookup_names == ("LibC", "LibA")


def test_read_dependency_names_preserves_duplicate_occurrences(tmp_path: Path) -> None:
    path = tmp_path / "Main.l"
    path.write_text("  Lib1  \n\nLib2\nlib1\n", encoding="cp1252")

    assert read_dependency_names(path) == ("Lib1", "Lib2", "lib1")


def test_read_dependency_declarations_preserves_raw_entries(tmp_path: Path) -> None:
    path = tmp_path / "Main.l"
    path.write_text("  Lib1  \n\nLib2\nlib1\n", encoding="cp1252")

    declarations = read_dependency_declarations(path)

    assert declarations.spellings == ("Lib1", "Lib2", "lib1")
    assert [entry.duplicate for entry in declarations.entries] == [False, False, True]
    assert declarations.entries[0].text == "  Lib1  "
    assert declarations.entries[0].span == SourceSpan(start=2, end=6, line=1, column=3)
    assert declarations.entries[0].logical_name == "Lib1"
    assert declarations.entries[0].trimmed is True
    assert declarations.entries[2].duplicate is True
    assert declarations.effective_names == ("Lib1", "Lib2")
    assert declarations.lookup_names == ("Lib2", "Lib1")


def test_resolved_artifact_derives_declarations_from_bare_dependencies(tmp_path: Path) -> None:
    artifact = ResolvedArtifact(
        code_path=tmp_path / "Main.s",
        resolved_base=tmp_path,
        library="libs",
        deps_path=None,
        sidecar=SidecarState.ABSENT,
        dependencies=("Lib1", "Lib2"),
    )

    assert artifact.dependency_declarations.spellings == ("Lib1", "Lib2")
    assert artifact.dependency_declarations.lookup_names == ("Lib2", "Lib1")


def test_non_cp1252_name_truncates_utf8_bytes_and_keeps_original_text() -> None:
    original = "A" + "Ω" * 50
    assert len(original.encode("utf-8")) == 101

    entry = parse_dependency_text(f"{original}\n").entries[0]

    assert entry.text == original
    assert entry.span == SourceSpan(start=0, end=len(original), line=1, column=1)
    assert entry.logical_name == original
    assert entry.effective_name == original
    assert entry.delivered_name == "A" + "Ω" * 49
    assert entry.folded_name == "A" + "Ω" * 49
    assert entry.truncated is True
    assert entry.is_truncated is True
    assert entry.problem is None
    assert entry.is_unsafe is False
