"""Atheris-based fuzz harness for the SattLine parser.

ClusterFuzzLite uses atheris-based fuzz targets.

``atheris.instrument_all()`` is called right before ``Setup`` so libFuzzer
receives real Python coverage feedback. (A ``with atheris.instrument_imports()``
block does not work here: importing this module as ``python -m ...`` loads the
``sattline_parser`` package, including ``api``/``preprocessing``, before the
fuzzer body runs, so the modules are already imported and never instrumented.)

This target parses input directly and lets **unexpected** exceptions escape so
atheris/ClusterFuzzLite reports them. Only expected invalid-input errors (Lark
``UnexpectedInput`` and :class:`~sattline_parser.preprocessing.PreprocessError`)
are absorbed; an internal ``ValueError``/``TypeError``/``KeyError`` from the
transformer or parser internals is treated as a fuzz failure.
"""

import importlib
import sys
from collections.abc import Callable
from typing import Protocol, runtime_checkable

from lark.exceptions import UnexpectedInput

from sattline_parser.api import parse_source_text
from sattline_parser.preprocessing import PreprocessError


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
        parse_source_text(source, log_failures=False)
    except (UnexpectedInput, PreprocessError):
        # Expected invalid SattLine input: not a crash.
        return


if __name__ == "__main__":
    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()
