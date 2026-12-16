"""Atheris-based fuzz harness for the SattLine byte and compressed decoders.

Only expected invalid-input errors (:class:`~sattline_parser.preprocessing.PreprocessError`
and undecodable source bytes) are absorbed; any unexpected exception (e.g. an
internal bug in the decoder's source-map construction) propagates to
atheris/ClusterFuzzLite.

``atheris.instrument_all()`` is called before ``Setup`` for Python coverage
feedback; an ``instrument_imports`` block cannot work because the
``sattline_parser`` package is already imported by the time this module body
runs (see ``parser_fuzzer`` for details).
"""

import sys

from fuzzing._atheris import load_atheris
from sattline_parser.api import decode_source_bytes
from sattline_parser.preprocessing import PreprocessError, decode_coded_stream, is_coded, preprocess_source

atheris = load_atheris()


def test_one_input(data: bytes) -> None:
    try:
        if is_coded(data):
            decode_coded_stream(data)
        text = decode_source_bytes(data)
        preprocess_source(text)
    except (PreprocessError, UnicodeError):
        # Expected malformed coded/compressed input: not a crash.
        return


if __name__ == "__main__":
    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()
