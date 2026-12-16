"""Tests for the helper scripts that gate documentation, coverage, and packaging."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tomllib
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Protocol, runtime_checkable

import pytest

from sattline_parser._json_types import JsonObject, load_json_object

from ._typing_support import assert_isinstance

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPTS = _REPO_ROOT / "scripts"


@runtime_checkable
class _CheckDocsModule(Protocol):
    def _slug(self, heading: str) -> str: ...

    def _anchors(self, path: Path) -> set[str]: ...

    def _check_links(self, path: Path, root: Path) -> list[str]: ...

    def _markdown_files(self, root: Path) -> list[Path]: ...

    def main(self, argv: list[str] | None = None) -> int: ...


@runtime_checkable
class _CheckBranchCoverageModule(Protocol):
    _JSON_REPORT: Path
    _XML_REPORT: Path

    def _scrubbed_env(self) -> dict[str, str]: ...

    def _remove_stale_reports(self) -> None: ...

    def _gate_failures(
        self,
        statements: int,
        covered_lines: int,
        branches: int,
        covered_branches: int,
    ) -> list[str]: ...


@runtime_checkable
class _BuiltinCatalogueModule(Protocol):
    def build(self, source: JsonObject) -> JsonObject: ...


@runtime_checkable
class _ProfileParseModule(Protocol):
    def main(self, argv: list[str] | None = None) -> int: ...

    def _report(self, path: Path, collected: dict[str, list[float]], text_length: int) -> None: ...


@runtime_checkable
class _SmokeInstalledModule(Protocol):
    def _check_installed_outside_checkout(self, package_file: Path, checkout: Path) -> None: ...

    def _child_env(self, base: Mapping[str, str] | None = None) -> dict[str, str]: ...


@runtime_checkable
class _CheckSdistModule(Protocol):
    REQUIRED_FILES: tuple[str, ...]

    def check_sdist(self, path: Path) -> list[str]: ...

    def main(self, argv: Sequence[str] | None = None) -> int: ...


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / f"{name}.py")
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {_SCRIPTS / name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


check_docs: _CheckDocsModule = assert_isinstance(_load("check_docs"), _CheckDocsModule)
check_branch_coverage: _CheckBranchCoverageModule = assert_isinstance(
    _load("check_branch_coverage"),
    _CheckBranchCoverageModule,
)
gen_builtin_catalogue: _BuiltinCatalogueModule = assert_isinstance(
    _load("gen_builtin_catalogue"),
    _BuiltinCatalogueModule,
)
profile_parse: _ProfileParseModule = assert_isinstance(_load("profile_parse"), _ProfileParseModule)
smoke_installed: _SmokeInstalledModule = assert_isinstance(_load("smoke_installed"), _SmokeInstalledModule)
check_sdist: _CheckSdistModule = assert_isinstance(_load("check_sdist"), _CheckSdistModule)


def test_slug_matches_github_heading_anchors() -> None:
    assert check_docs._slug("Artifact formats") == "artifact-formats"
    assert check_docs._slug("`rules`") == "rules"
    assert check_docs._slug("[Distribution](x.md) companion") == "distribution-companion"
    assert check_docs._slug("Strict versus lenient: a/b") == "strict-versus-lenient-ab"


def test_anchors_suffix_repeated_headings(tmp_path: Path) -> None:
    page = tmp_path / "page.md"
    page.write_text(
        "# Title\n\n## Artifact formats\n\n## Artifact formats\n\n```\n## Not a heading\n```\n",
        encoding="utf-8",
    )

    assert check_docs._anchors(page) == {"title", "artifact-formats", "artifact-formats-1"}


def test_check_links_validates_relative_links_and_anchors(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    target = docs / "target.md"
    target.write_text("# Target page\n\n## Detail\n", encoding="utf-8")
    page = docs / "page.md"
    page.write_text("# Page\n\n[ok](target.md#detail)\n[self](#page)\n[web](https://example.com/x)\n", encoding="utf-8")

    assert check_docs._check_links(page, tmp_path) == []

    page.write_text("[missing file](gone.md)\n[missing anchor](target.md#nope)\n", encoding="utf-8")

    assert check_docs._check_links(page, tmp_path) == [
        "docs/page.md: missing link target gone.md",
        "docs/page.md: missing anchor #nope in target.md#nope",
    ]


def test_markdown_files_covers_nested_docs_fragments_root_and_src_files(tmp_path: Path) -> None:
    (tmp_path / "docs" / "sub").mkdir(parents=True)
    (tmp_path / "docs" / "sub" / "nested.md").write_text("# Nested\n", encoding="utf-8")
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "README.md").write_text("# Package\n", encoding="utf-8")
    (tmp_path / "changelog.d").mkdir()
    (tmp_path / "changelog.d" / "slug.added.md").write_text("- **Add.** x\n", encoding="utf-8")
    for name in ("README.md", "AGENTS.md", "CHANGELOG.md", "SECURITY.md"):
        (tmp_path / name).write_text(f"# {name}\n", encoding="utf-8")

    files = check_docs._markdown_files(tmp_path)

    assert tmp_path / "docs" / "sub" / "nested.md" in files
    assert tmp_path / "src" / "pkg" / "README.md" in files
    assert tmp_path / "changelog.d" / "slug.added.md" in files
    assert tmp_path / "SECURITY.md" in files
    assert tmp_path / "README.md" in files


def test_check_docs_fails_closed_on_missing_root_or_docs_directory(tmp_path: Path) -> None:
    assert check_docs.main(["--root", str(tmp_path / "absent")]) == 1

    empty_root = tmp_path / "empty"
    empty_root.mkdir()
    assert check_docs.main(["--root", str(empty_root)]) == 1

    docs_root = tmp_path / "docs-root"
    (docs_root / "docs").mkdir(parents=True)
    assert check_docs.main(["--root", str(docs_root)]) == 1


def test_check_docs_mermaid_extraction_is_idempotent_and_collision_free(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    (docs / "a").mkdir(parents=True)
    diagram = "# Page\n\n```mermaid\ngraph TD\nA-->B\n```\n"
    (docs / "a-b.md").write_text(diagram, encoding="utf-8")
    (docs / "a" / "b.md").write_text(diagram, encoding="utf-8")
    destination = tmp_path / "mermaid"
    destination.mkdir()
    stale = destination / "stale.mmd"
    stale.write_text("old", encoding="utf-8")

    assert check_docs.main(["--root", str(tmp_path), "--mermaid-dir", str(destination)]) == 0
    first = sorted(destination.glob("*.mmd"))
    assert len(first) == 2
    assert stale not in first

    assert check_docs.main(["--root", str(tmp_path), "--mermaid-dir", str(destination)]) == 0
    assert sorted(destination.glob("*.mmd")) == first


def test_scrubbed_env_drops_pytest_and_coverage_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k narrow")
    monkeypatch.setenv("PYTEST_PLUGINS", "some_plugin")
    monkeypatch.setenv("COVERAGE_RCFILE", "/tmp/coverage.ini")
    monkeypatch.setenv("COVERAGE_PROCESS_START", "/tmp/coverage.ini")
    monkeypatch.setenv("COVERAGE_FILE", "/tmp/.coverage.custom")
    monkeypatch.setenv("COV_CORE_SOURCE", "src")
    monkeypatch.setenv("SATT_LINE_KEEP", "1")

    env = check_branch_coverage._scrubbed_env()

    assert "PYTEST_ADDOPTS" not in env
    assert "PYTEST_PLUGINS" not in env
    assert "COVERAGE_RCFILE" not in env
    assert "COVERAGE_PROCESS_START" not in env
    assert "COVERAGE_FILE" not in env
    assert "COV_CORE_SOURCE" not in env
    assert env["SATT_LINE_KEEP"] == "1"


def test_branch_coverage_removes_stale_reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    json_report = tmp_path / "coverage-branch.json"
    xml_report = tmp_path / "coverage.xml"
    json_report.write_text("{}", encoding="utf-8")
    xml_report.write_text("<coverage/>", encoding="utf-8")
    monkeypatch.setattr(check_branch_coverage, "_JSON_REPORT", json_report)
    monkeypatch.setattr(check_branch_coverage, "_XML_REPORT", xml_report)

    check_branch_coverage._remove_stale_reports()

    assert not json_report.exists()
    assert not xml_report.exists()


def test_branch_coverage_gate_rejects_zero_denominators_and_low_totals() -> None:
    assert check_branch_coverage._gate_failures(0, 0, 0, 0) == [
        "line coverage has zero measured statements",
        "branch coverage has zero measured branches",
    ]
    assert check_branch_coverage._gate_failures(100, 99, 100, 100) == ["line coverage 99.00% < 100.00%"]
    assert check_branch_coverage._gate_failures(100, 100, 100, 99) == ["branch coverage 99.00% < 100.00%"]
    assert check_branch_coverage._gate_failures(100, 100, 100, 100) == []


def _minimal_catalogue_source() -> JsonObject:
    return load_json_object(
        json.dumps(
            {
                "primary_source": {"title": "Manual", "edition": "1", "sections": "1"},
                "additional_sources": [{"title": "Other", "edition": "1", "names": ["alpha"]}],
                "not_located": [],
                "aliases": {"AliasName": "alpha"},
                "availability": {
                    "universal_complete": False,
                    "configuration_bound": {"count": 0, "included": False, "reason": "none"},
                },
                "functions": {
                    "alpha": {
                        "kind": "function",
                        "return_type": None,
                        "precision_scangroup": False,
                        "typed": True,
                        "parameters": [
                            {
                                "name": "Value",
                                "datatype": "Integer",
                                "direction": "in",
                                "sorting": "RS",
                                "ownership": "RO",
                            }
                        ],
                    }
                },
                "internal": [],
            }
        ),
        path="test.catalogue",
    )


def _mutate_unknown_top(source: JsonObject) -> None:
    source["bogus"] = 1


def _json_object(value: object) -> JsonObject:
    return load_json_object(json.dumps(value), path="test.object")


def _mutate_unknown_function_key(source: JsonObject) -> None:
    source["functions"] = _json_object(
        {
            "alpha": {
                "kind": "function",
                "return_type": None,
                "precision_scangroup": False,
                "typed": True,
                "parameters": [],
                "bogus": True,
            }
        }
    )


def _mutate_alias_target(source: JsonObject) -> None:
    source["aliases"] = _json_object({"AliasName": "Alpha"})


def _mutate_missing_alias_target(source: JsonObject) -> None:
    source["aliases"] = _json_object({"AliasName": "missing"})


def _mutate_duplicate_not_located(source: JsonObject) -> None:
    source["not_located"] = ["alpha", "alpha"]


def _mutate_overlapping_buckets(source: JsonObject) -> None:
    source["not_located"] = ["alpha"]
    source["internal"] = ["alpha"]


def _mutate_mixed_not_located(source: JsonObject) -> None:
    source["not_located"] = [1]


def _mutate_availability_key(source: JsonObject) -> None:
    source["availability"] = _json_object(
        {
            "universal_complete": False,
            "configuration_bound": {"count": 0, "included": False, "reason": "none"},
            "extra": True,
        }
    )


def _mutate_primary_source_key(source: JsonObject) -> None:
    source["primary_source"] = _json_object({"title": "Manual", "edition": "1", "sections": "1", "extra": "x"})


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (_mutate_unknown_top, "unknown keys bogus"),
        (_mutate_unknown_function_key, "unknown keys bogus"),
        (_mutate_alias_target, "alias target must be casefolded"),
        (_mutate_missing_alias_target, "alias target 'missing' is absent"),
        (_mutate_duplicate_not_located, "duplicate value 'alpha'"),
        (_mutate_overlapping_buckets, "listed as both internal and not_located"),
        (_mutate_mixed_not_located, "non-empty casefolded strings"),
        (_mutate_availability_key, "unknown keys extra"),
        (_mutate_primary_source_key, "unknown keys extra"),
    ],
)
def test_builtin_catalogue_validation_rejects_invalid_schema(
    mutate: Callable[[JsonObject], None],
    message: str,
) -> None:
    source = _minimal_catalogue_source()
    mutate(source)
    with pytest.raises(SystemExit, match=message):
        gen_builtin_catalogue.build(source)


def test_generator_checks_use_checkout_package_without_pythonpath(tmp_path: Path) -> None:
    fake_root = tmp_path / "fake"
    fake_package = fake_root / "sattline_parser"
    fake_package.mkdir(parents=True)
    (fake_package / "__init__.py").write_text(
        "raise AssertionError('ambient installed package must not be imported')\n",
        encoding="utf-8",
    )
    env = {**os.environ, "PYTHONPATH": str(fake_root)}
    for script in ("gen_builtin_catalogue.py", "gen_rule_table.py"):
        completed = subprocess.run(
            [sys.executable, str(_SCRIPTS / script), "--check"],
            capture_output=True,
            text=True,
            check=False,
            env=env,
            cwd=tmp_path,
        )
        assert completed.returncode == 0, completed.stderr


def test_profile_parse_validates_arguments_and_missing_paths(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as error:
        profile_parse.main(["--repeat", "0", str(tmp_path / "source.s")])
    assert error.value.code == 2

    missing = tmp_path / "missing.s"
    profile_file = tmp_path / "out.prof"
    assert profile_parse.main(["--profile", str(profile_file), str(missing)]) == 1
    assert not profile_file.exists()


def test_profile_parse_report_uses_loaded_size_without_rereading(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    collected = {name: [0.1] for name in ("read_decode", "preprocess", "parse", "remap", "transform", "total")}
    profile_parse._report(tmp_path / "absent.s", collected, 2_000_000)

    output = capsys.readouterr().out
    assert "2.0 MB" in output


def test_smoke_installed_requires_package_outside_checkout_and_scrubs_child_env(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    outside = tmp_path / "venv" / "site-packages" / "sattline_parser" / "__init__.py"
    outside.parent.mkdir(parents=True)
    smoke_installed._check_installed_outside_checkout(outside, checkout)

    inside = checkout / "src" / "sattline_parser" / "__init__.py"
    inside.parent.mkdir(parents=True)
    with pytest.raises(RuntimeError, match="imported from checkout path"):
        smoke_installed._check_installed_outside_checkout(inside, checkout)

    environment = smoke_installed._child_env(
        {
            "PYTHONPATH": "src",
            "PYTHONHOME": "/opt/python",
            "PYTHONSTARTUP": "startup.py",
            "KEEP": "1",
        }
    )
    assert environment == {"KEEP": "1"}


def _write_sdist(path: Path, files: Sequence[str]) -> None:
    with tarfile.open(path, "w:gz") as archive:
        for relative in files:
            data = b"x\n"
            info = tarfile.TarInfo(f"package-1.0/{relative}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))


def test_check_sdist_requires_promised_paths(tmp_path: Path) -> None:
    archive = tmp_path / "package-1.0.tar.gz"
    _write_sdist(archive, check_sdist.REQUIRED_FILES)
    assert check_sdist.check_sdist(archive) == []
    assert check_sdist.main([str(archive)]) == 0

    incomplete = tmp_path / "incomplete-1.0.tar.gz"
    _write_sdist(incomplete, ("CHANGELOG.md",))
    errors = check_sdist.check_sdist(incomplete)
    assert any("missing docs/README.md" in error for error in errors)
    assert check_sdist.main([str(incomplete)]) == 1
    assert check_sdist.check_sdist(tmp_path / "missing.tar.gz") == [
        f"{tmp_path / 'missing.tar.gz'}: sdist archive is missing"
    ]


def test_coverage_exclude_pattern_only_matches_one_line_stub_definitions() -> None:
    data = tomllib.loads((_REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = data["tool"]["coverage"]["report"]["exclude_also"]
    assert len(patterns) == 1
    pattern = patterns[0]
    assert re.search(pattern, "def stub(): ...\n") is not None
    assert re.search(pattern, "    ...\n") is None
    assert re.search(pattern, "def concrete():\n    ...\n") is None
