"""Atheris-based fuzz harness for the SattLine parser.

ClusterFuzzLite uses atheris-based fuzz targets.

``atheris.instrument_all()`` is called right before ``Setup`` so libFuzzer
receives real Python coverage feedback. (A ``with atheris.instrument_imports()``
block does not work here: importing this module as ``python -m ...`` loads the
``sattline_parser`` package, including ``api``/``preprocessing``, before the
fuzzer body runs, so the modules are already imported and never instrumented.)

This target parses raw input bytes through ``parse_source_bytes`` so coded
streams, compressed markers, and Windows-1252 bytes exercise the real decoding
path. It lets **unexpected** exceptions escape so atheris/ClusterFuzzLite
reports them. Only expected invalid-input errors (Lark ``UnexpectedInput``,
``PreprocessError``, and undecodable source bytes) are absorbed; an internal
``ValueError``/``TypeError``/``KeyError`` from the transformer or parser
internals is treated as a fuzz failure.
"""

import sys

from lark.exceptions import UnexpectedInput

from fuzzing._atheris import load_atheris
from sattline_parser.api import parse_source_bytes
from sattline_parser.preprocessing import PreprocessError

atheris = load_atheris()


def test_one_input(data: bytes) -> None:
    try:
        parse_source_bytes(data, log_failures=False)
    except (UnexpectedInput, PreprocessError, UnicodeDecodeError):
        # Expected invalid SattLine input: not a crash.
        return


if __name__ == "__main__":
    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()
