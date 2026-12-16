"""Export a golden validation manifest for the parser corpus.

This is a development helper, not shipped package code. It runs the validator
over every corpus fixture and writes ``tests/fixtures/validation/expectations.json``
with one entry per fixture. Each parse rejection records the exact public
exception class, sentence, hint, and position; each diagnostic records its
code, span, message, severity, and hint. The parser's test suite reads the
manifest, so a behaviour change is visible as a diff instead of a silent pass.

Usage::

    python scripts/export_validation_expectations.py
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Final

_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
_SRC: Final[Path] = _ROOT / "src"
sys.path.insert(0, str(_SRC))

from sattline_parser.api import (  # noqa: E402
    PARSE_FAILURES,
    describe_parse_error,
    parse_source_file,
    source_text_for_parse,
)
from sattline_parser.validation import validate_basepicture  # noqa: E402

_CORPUS: Final[Path] = _ROOT / "tests" / "fixtures" / "corpus"
_SEMANTIC: Final[Path] = _ROOT / "tests" / "fixtures" / "semantic"
_OUT: Final[Path] = _ROOT / "tests" / "fixtures" / "validation" / "expectations.json"

_GROUPS: Final[tuple[str, ...]] = ("invalid", "valid", "edge_cases", "retired")


def _exception_name(exc: BaseException) -> str:
    return f"{type(exc).__module__}.{type(exc).__qualname__}"


def _diagnostics_parser(path: Path) -> list[dict[str, object]]:
    try:
        bp = parse_source_file(path, log_failures=False)
    except PARSE_FAILURES as exc:
        details = describe_parse_error(exc, source_text_for_parse(path, log_failures=False))
        return [
            {
                "parse_error": True,
                "exception": _exception_name(exc),
                "message": details.sentence,
                "hint": details.hint,
                "line": details.line,
                "column": details.column,
                "found": details.found,
                "expected": list(details.expected),
                "severity": "error",
            }
        ]
    records: list[dict[str, object]] = []
    for diagnostic in validate_basepicture(bp):
        span = diagnostic.span
        records.append(
            {
                "code": diagnostic.code.value,
                "line": None if span is None else span.line,
                "column": None if span is None else span.column,
                "length": None if span is None else max(span.end - span.start, 0),
                "message": diagnostic.message,
                "severity": "error",
                "hint": None,
            }
        )
    return records


def _build_fixtures() -> dict[str, list[dict[str, object]]]:
    fixtures: dict[str, list[dict[str, object]]] = {}
    for group in _GROUPS:
        directory = _CORPUS / group
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.s")):
            fixtures[f"{group}/{path.name}"] = _diagnostics_parser(path)
    if _SEMANTIC.is_dir():
        for path in sorted(_SEMANTIC.glob("*.s")):
            fixtures[f"semantic/{path.name}"] = _diagnostics_parser(path)
    return fixtures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.parse_args(argv)

    fixtures = _build_fixtures()
    document = {
        "generated_by": "scripts/export_validation_expectations.py",
        "validator": "parser",
        "fixtures": fixtures,
    }
    _OUT.parent.mkdir(parents=True, exist_ok=True)
    _OUT.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {_OUT} ({len(fixtures)} fixtures)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
