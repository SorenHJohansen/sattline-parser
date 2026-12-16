"""Atheris-based fuzz harness for graphics and distribution companion text.

Both companion parsers accept text and report malformed content through typed
errors or message lists. The target absorbs only those expected rejections;
internal exceptions propagate.
"""

import contextlib
import sys

from fuzzing._atheris import load_atheris
from sattline_parser.api import decode_source_bytes
from sattline_parser.preprocessing import PreprocessError
from sattline_parser.project import (
    DistributionParseError,
    GraphicsParseError,
    parse_distribution_text,
    parse_graphics_text,
)

atheris = load_atheris()


def test_one_input(data: bytes) -> None:
    try:
        text = decode_source_bytes(data)
    except (PreprocessError, UnicodeError):
        return
    with contextlib.suppress(GraphicsParseError):
        parse_graphics_text(text)
    with contextlib.suppress(DistributionParseError):
        parse_distribution_text(text)


if __name__ == "__main__":
    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()
