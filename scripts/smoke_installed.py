"""Smoke test for an *installed* sattline-parser artifact (wheel or sdist).

Run from a clean virtualenv that only contains the built artifact (plus the
runtime deps it pulls in). Verifies:
- the package imports from outside the checkout and reports a CalVer version
- grammar, scanner, builtin catalogue, and the PEP 561 marker ship with the
  package
- a small valid SattLine source parses, transforms, and produces a BasePicture
- the public API surface works
- the ``sattline`` console script and ``python -m sattline_parser`` both reach
  the CLI and emit the documented ``sattline.v1.version`` payload
- ``rules --json`` and ``check --json`` emit their documented schemas
"""

from __future__ import annotations

import importlib.resources
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

import sattline_parser
from sattline_parser import __version__, create_parser, describe_parse_error, parse_source_text, preprocess_source
from sattline_parser._json_types import JsonObject, load_json_object

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRUBBED_CHILD_ENV = ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP")

_PROGRAM = (
    '"SyntaxVersion"\n'
    '"OriginalFileDate"\n'
    '"ProgramDate"\n'
    "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ENDDEF (*BasePicture*);\n"
)


def _check_installed_outside_checkout(package_file: Path, checkout: Path) -> None:
    package_path = package_file.resolve()
    checkout_path = checkout.resolve()
    if package_path.is_relative_to(checkout_path):
        raise RuntimeError(
            f"sattline_parser was imported from checkout path {package_path}; "
            "run smoke_installed.py inside a clean virtualenv with the built artifact installed"
        )


def _child_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    environment = dict(os.environ if base is None else base)
    for name in _SCRUBBED_CHILD_ENV:
        environment.pop(name, None)
    return environment


def _check_resources() -> None:
    package = importlib.resources.files("sattline_parser")
    grammar = package.joinpath("grammar", "sattline.lark")
    if not grammar.is_file():
        raise RuntimeError("grammar resource grammar/sattline.lark is missing from the installed package")
    if not package.joinpath("preprocessing", "scanner_tokens.json").is_file():
        raise RuntimeError("scanner token resource preprocessing/scanner_tokens.json is missing from the package")
    if not package.joinpath("builtins", "catalogue.json").is_file():
        raise RuntimeError("builtin catalogue resource builtins/catalogue.json is missing from the package")
    if not package.joinpath("py.typed").is_file():
        raise RuntimeError("PEP 561 marker py.typed is missing from the installed package")


def _check_public_api() -> None:
    parser = create_parser()
    bp = parse_source_text(_PROGRAM, parser=parser)
    if bp.moduledef is None or bp.moduledef.clipping_bounds != ((-1.0, -1.0), (1.0, 1.0)):
        raise RuntimeError("ModuleDef was not transformed correctly")

    for api in (create_parser, parse_source_text, describe_parse_error, preprocess_source):
        if not callable(api):
            raise RuntimeError(f"public API {api!r} is not callable")


def _check_json(command: list[str], *, schema: str, label: str) -> JsonObject:
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
            env=_child_env(),
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{label} timed out") from exc
    if completed.returncode != 0:
        raise RuntimeError(f"{label} exited {completed.returncode}: {completed.stderr.strip()}")
    payload = load_json_object(completed.stdout, path=label)
    if payload.get("schema") != schema:
        raise RuntimeError(f"{label} emitted an unexpected payload: {completed.stdout.strip()}")
    return payload


def _check_cli() -> None:
    console = _console_script()
    version_payload = _check_json(
        [console, "version", "--json"], schema="sattline.v1.version", label="sattline version"
    )
    if version_payload.get("version") != __version__:
        raise RuntimeError(f"sattline version reported {version_payload.get('version')!r}, expected {__version__!r}")

    module_payload = _check_json(
        [sys.executable, "-m", "sattline_parser", "version", "--json"],
        schema="sattline.v1.version",
        label="python -m sattline_parser",
    )
    if module_payload.get("version") != __version__:
        raise RuntimeError(
            f"python -m sattline_parser reported {module_payload.get('version')!r}, expected {__version__!r}"
        )

    rules_payload = _check_json(
        [console, "rules", "--json"],
        schema="sattline.v1.rules",
        label="sattline rules --json",
    )
    rules = rules_payload.get("rules")
    if not isinstance(rules, list) or not rules:
        raise RuntimeError("sattline rules --json emitted no rules")

    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "Program.s"
        source.write_text(_PROGRAM, encoding="utf-8")
        check_payload = _check_json(
            [console, "check", str(source), "--json"],
            schema="sattline.v1.check",
            label="sattline check --json",
        )
        if check_payload.get("ok") is not True:
            raise RuntimeError(f"sattline check --json reported failure: {check_payload}")


def _console_script() -> str:
    """The installed ``sattline`` script: beside the interpreter, else on ``PATH``."""
    for candidate in (Path(sys.executable).with_name("sattline"), Path(sys.executable).with_name("sattline.exe")):
        if candidate.is_file():
            return str(candidate)
    found = shutil.which("sattline")
    if found is None:
        raise RuntimeError("the sattline console script is missing from the installed environment")
    return found


def main() -> None:
    _check_installed_outside_checkout(Path(sattline_parser.__file__), _REPO_ROOT)
    _check_resources()
    _check_public_api()
    _check_cli()
    print(f"smoke OK (sattline-parser {__version__})")


if __name__ == "__main__":
    main()
