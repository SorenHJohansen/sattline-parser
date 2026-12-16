"""Shared optional Atheris loader for the fuzz entry points."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Protocol, runtime_checkable


@runtime_checkable
class AtherisModule(Protocol):
    instrument_all: Callable[[], None]
    Setup: Callable[[list[str], Callable[[bytes], None]], None]
    Fuzz: Callable[[], None]


def load_atheris() -> AtherisModule:
    module = importlib.import_module("atheris")
    if not isinstance(module, AtherisModule):
        raise RuntimeError("atheris module does not expose the expected fuzzing API")
    return module
