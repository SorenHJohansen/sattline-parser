"""Atheris-based fuzz harness for parsing plus strict validation.

The target exercises ``parse_source_bytes``, ``validate_basepicture``, and the
composed ``parse_and_validate`` entry point over raw bytes. Only expected
invalid-input errors are absorbed; validator or transformer defects propagate.
"""

import sys

from lark.exceptions import UnexpectedInput

from fuzzing._atheris import load_atheris
from sattline_parser.api import decode_source_bytes, parse_and_validate, parse_source_bytes
from sattline_parser.preprocessing import PreprocessError
from sattline_parser.validation import validate_basepicture

atheris = load_atheris()


def test_one_input(data: bytes) -> None:
    try:
        picture = parse_source_bytes(data, log_failures=False)
        validate_basepicture(picture)
        text = decode_source_bytes(data)
        parse_and_validate(text, log_failures=False)
    except (UnexpectedInput, PreprocessError, UnicodeDecodeError):
        # Expected invalid input: not a crash.
        return


if __name__ == "__main__":
    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()
