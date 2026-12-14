"""Focused branch tests for the typing-hardening boundaries in Wave 2 PC."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from sattline_parser.cli.cmds import diff
from sattline_parser.formatting import UnsupportedFormattingError
from sattline_parser.formatting import source as formatting_source

from ._typing_support import invalid_value


def test_tailed_coordinates_reject_a_malformed_coordinate_box() -> None:
    with pytest.raises(UnsupportedFormattingError, match="coordinate shape"):
        formatting_source._tailed_coords_text(((1.0, 2.0), 1.0), (), (), 0)


def test_diff_counts_ignore_a_non_mapping_and_a_non_object_counts_field() -> None:
    summary: Mapping[str, object] = {"counts": []}

    assert diff._counts(invalid_value(["not", "a", "mapping"])) == {}
    assert diff._counts(summary) == {}
