"""Atheris-based fuzz harness for the source formatter round-trip.

Parsed sources are formatted and reparsed and must format to the same text,
which checks idempotence and that the formatter output remains valid SattLine.
Expected parse/format rejections are absorbed; any internal defect propagates.
"""

import sys

from lark.exceptions import UnexpectedInput

from fuzzing._atheris import load_atheris
from sattline_parser.api import parse_source_bytes, parse_source_text
from sattline_parser.formatting import UnsupportedFormattingError, format_source
from sattline_parser.preprocessing import PreprocessError

atheris = load_atheris()


def test_one_input(data: bytes) -> None:
    try:
        picture = parse_source_bytes(data, log_failures=False)
        formatted = format_source(picture)
    except (UnexpectedInput, PreprocessError, UnicodeDecodeError, UnsupportedFormattingError):
        return
    try:
        reparsed = parse_source_text(formatted, log_failures=False)
    except (UnexpectedInput, PreprocessError):
        raise AssertionError("formatter produced text that the parser rejects") from None
    second = format_source(reparsed)
    if second != formatted:
        raise AssertionError("formatter output is not idempotent")


if __name__ == "__main__":
    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()
