"""Atheris-based fuzz harness for the compressed text decoder.

Only expected invalid-input errors (:class:`~sattline_parser.preprocessing.PreprocessError`)
are absorbed; any unexpected exception (e.g. an internal bug in the decoder's
source-map construction) propagates to atheris/ClusterFuzzLite.

``atheris.instrument_all()`` is called before ``Setup`` for Python coverage
feedback; an ``instrument_imports`` block cannot work because the
``sattline_parser`` package is already imported by the time this module body
runs (see ``parser_fuzzer`` for details).
"""

import importlib
import sys
from collections.abc import Callable
from typing import Protocol, runtime_checkable

from sattline_parser.preprocessing import PreprocessError
from sattline_parser.preprocessing.compressed import preprocess_source


@runtime_checkable
class _AtherisModule(Protocol):
    instrument_all: Callable[[], None]
    Setup: Callable[[list[str], Callable[[bytes], None]], None]
    Fuzz: Callable[[], None]


def _load_atheris() -> _AtherisModule:
    module = importlib.import_module("atheris")
    if not isinstance(module, _AtherisModule):
        raise RuntimeError("atheris module does not expose the expected fuzzing API")
    return module


atheris = _load_atheris()


def test_one_input(data: bytes) -> None:
    source = data.decode("utf-8", errors="replace")
    try:
        preprocess_source(source)
    except PreprocessError:
        # Expected malformed compressed input: not a crash.
        return


if __name__ == "__main__":
    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()
