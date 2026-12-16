"""Atheris-based fuzz harness for loading a one-file project from raw bytes.

The target writes the fuzz input as ``Main.s`` in a private temporary root and
loads it through the public project loader. Expected project/parse/decode
failures are absorbed; internal exceptions propagate.
"""

from __future__ import annotations

import atexit
import shutil
import sys
import tempfile
from pathlib import Path

from lark.exceptions import UnexpectedInput

from fuzzing._atheris import load_atheris
from sattline_parser.preprocessing import PreprocessError
from sattline_parser.project import LoadMode, LoadValidation, ProjectLoadError, SattLineProject

atheris = load_atheris()

_ROOT = Path(tempfile.mkdtemp(prefix="sattline-fuzz-project-"))
atexit.register(shutil.rmtree, _ROOT, True)
_TARGET = _ROOT / "Main.s"


def test_one_input(data: bytes) -> None:
    _TARGET.write_bytes(data)
    try:
        SattLineProject.load(
            [_ROOT],
            mode=LoadMode.DRAFT,
            targets=("Main",),
            validate=LoadValidation.NONE,
            cache_dir=None,
        )
    except (ProjectLoadError, UnexpectedInput, PreprocessError, UnicodeError, OSError):
        return


if __name__ == "__main__":
    atheris.instrument_all()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()
