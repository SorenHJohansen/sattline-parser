"""Profile parser AST cache phases, source proofs, and decoded class costs.

Loads a project cold and warm through ``SattLineProject.load`` and reports the
``LoadStats`` phase timings and counters, signed cache entry sizes, decoded
object and leaf class costs, and manifest/source-proof timing.

Usage:
    python scripts/profile_cache.py --fixture [--repeat N] [--decode-repeats N]
    python scripts/profile_cache.py ROOT [ROOT ...] [--target NAME]

``--fixture`` generates a deterministic five-unit synthetic project in a
private temporary directory. The cache and fixture are discarded when the
script exits. Warm timings are medians over ``--repeat`` loads.
"""

from __future__ import annotations

import argparse
import os
import platform
import statistics
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from time import perf_counter

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from sattline_parser.project import (  # noqa: E402
    ASTCacheProfile,
    FileASTCache,
    LoadMode,
    LoadStats,
    SattLineProject,
    parser_cache_status,
    source_snapshot,
)

_FIXTURE_LIBRARIES = 4
_FIXTURE_VARIABLES = 40
_FIXTURE_EQUATIONS = 80
_COUNTER_NAMES = (
    "root_listings",
    "files_stat_ed",
    "bytes_read",
    "bytes_hashed",
    "ast_hits",
    "ast_misses",
    "ast_saves",
    "lookup_hits",
    "lookup_misses",
)
_HEADER_TEMPLATE = (
    '"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-04-23-12:00:00.000, name: {name}"\n'
)


def _synthetic_source(name: str, *, variable_count: int, equation_count: int) -> str:
    variables = "".join(f"   Value{index}: integer := 0;\n" for index in range(variable_count))
    equations = "".join(
        f"      Value{index % variable_count} = Abs(Value{(index + 1) % variable_count});\n"
        for index in range(equation_count)
    )
    return (
        _HEADER_TEMPLATE.format(name=name)
        + "BasePicture Invocation\n"
        + "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        + "    ) : MODULEDEFINITION DateCode_ 1\n"
        + "LOCALVARIABLES\n"
        + variables
        + "ModuleDef\n"
        + "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "ModuleCode\n"
        + "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        + equations
        + "ENDDEF (*BasePicture*);\n"
    )


def _write_fixture(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    libraries = tuple(f"Lib{index}" for index in range(_FIXTURE_LIBRARIES))
    for name in (*libraries, "Main"):
        source = _synthetic_source(name, variable_count=_FIXTURE_VARIABLES, equation_count=_FIXTURE_EQUATIONS)
        (root / f"{name}.s").write_bytes(source.encode("cp1252"))
    (root / "Main.l").write_text("".join(f"{name}\n" for name in libraries), encoding="utf-8")


def _stats_fields(stats: LoadStats) -> tuple[tuple[str, float], ...]:
    return (
        ("discovery_seconds", stats.discovery_seconds),
        ("parse_seconds", stats.parse_seconds),
        ("ast_read_seconds", stats.ast_read_seconds),
        ("ast_signature_seconds", stats.ast_signature_seconds),
        ("decode_seconds", stats.decode_seconds),
        ("ast_save_seconds", stats.ast_save_seconds),
        ("freeze_seconds", stats.freeze_seconds),
        ("copy_freeze_seconds", stats.copy_freeze_seconds),
        ("assembly_seconds", stats.assembly_seconds),
        ("validation_seconds", stats.validation_seconds),
    )


def _median_stats(rows: list[LoadStats]) -> dict[str, float]:
    return {
        "discovery_seconds": statistics.median(row.discovery_seconds for row in rows),
        "parse_seconds": statistics.median(row.parse_seconds for row in rows),
        "ast_read_seconds": statistics.median(row.ast_read_seconds for row in rows),
        "ast_signature_seconds": statistics.median(row.ast_signature_seconds for row in rows),
        "decode_seconds": statistics.median(row.decode_seconds for row in rows),
        "ast_save_seconds": statistics.median(row.ast_save_seconds for row in rows),
        "freeze_seconds": statistics.median(row.freeze_seconds for row in rows),
        "copy_freeze_seconds": statistics.median(row.copy_freeze_seconds for row in rows),
        "assembly_seconds": statistics.median(row.assembly_seconds for row in rows),
        "validation_seconds": statistics.median(row.validation_seconds for row in rows),
    }


def _counter_values(stats: LoadStats) -> dict[str, int]:
    return {
        "root_listings": stats.root_listings,
        "files_stat_ed": stats.files_stat_ed,
        "bytes_read": stats.bytes_read,
        "bytes_hashed": stats.bytes_hashed,
        "ast_hits": stats.ast_hits,
        "ast_misses": stats.ast_misses,
        "ast_saves": stats.ast_saves,
        "lookup_hits": stats.lookup_hits,
        "lookup_misses": stats.lookup_misses,
    }


def _median_counters(rows: list[dict[str, int]]) -> dict[str, int]:
    return {name: int(statistics.median(row[name] for row in rows)) for name in _COUNTER_NAMES}


def _measure_source_proofs(project: SattLineProject, *, repeats: int) -> tuple[float, int, int]:
    paths = sorted({program.source_path for program in project.programs().values() if program.source_path is not None})
    if not paths:
        return 0.0, 0, 0
    samples: list[float] = []
    file_count = 0
    byte_count = 0
    for _ in range(repeats):
        started = perf_counter()
        for path in paths:
            snapshot = source_snapshot(path)
            if snapshot is None:
                raise RuntimeError(f"cannot build source proof for {path}")
            if not samples:
                file_count += 1
                byte_count += snapshot.size
        samples.append(perf_counter() - started)
    return statistics.median(samples), file_count, byte_count


def _measure_cache_status(cache_dir: Path, *, repeats: int) -> float:
    samples: list[float] = []
    for _ in range(repeats):
        started = perf_counter()
        parser_cache_status(cache_dir)
        samples.append(perf_counter() - started)
    return statistics.median(samples)


def _format_counters(rows: Mapping[str, int]) -> str:
    return " ".join(f"{name}={rows[name]}" for name in _COUNTER_NAMES)


def _validated_roots(roots: list[Path]) -> list[Path] | None:
    valid: list[Path] = []
    for root in roots:
        if not root.is_dir():
            print(f"skip: {root} is not a directory", file=sys.stderr)
            continue
        valid.append(root)
    if not valid:
        print("profile-cache: no project roots", file=sys.stderr)
        return None
    return valid


def _report(
    cold: LoadStats,
    warm: dict[str, float],
    cold_counters: dict[str, int],
    warm_counters: dict[str, int],
    profile: ASTCacheProfile,
    *,
    repeats: int,
    decode_repeats: int,
    cache_status_seconds: float,
    source_proof: tuple[float, int, int],
) -> None:
    print(f"cold (ast_hits={cold.ast_hits}, ast_misses={cold.ast_misses}, ast_saves={cold.ast_saves})")
    for name, value in _stats_fields(cold):
        print(f"  {name:<24}{value * 1000.0:>10.3f} ms")
    print(f"counters cold {_format_counters(cold_counters)}")
    print(f"warm median over {repeats} load(s)")
    for name, value in warm.items():
        print(f"  {name:<24}{value * 1000.0:>10.3f} ms")
    print(f"counters warm median {_format_counters(warm_counters)}")
    print(
        f"cache entries={profile.entries} skipped_entries={profile.skipped_entries} "
        f"entry_bytes={profile.entry_bytes} payload_bytes={profile.payload_bytes}"
    )
    classes = sorted(profile.decode.classes, key=lambda cost: (-cost.exclusive_seconds, cost.name))
    measured = sum(cost.exclusive_seconds for cost in classes)
    print(f"decode profile wall={profile.decode.total_seconds * 1000.0:.3f} ms over {decode_repeats} pass(es)")
    print("  class                    count   exclusive_ms   share")
    for cost in classes:
        share = (cost.exclusive_seconds / measured * 100.0) if measured else 0.0
        print(f"  {cost.name:<22}{cost.count:>10d}{cost.exclusive_seconds * 1000.0:>15.3f}{share:>8.1f}%")
    source_proof_seconds, source_files, source_bytes = source_proof
    print(f"manifest and source proof (median over {repeats})")
    print(f"  cache metadata/source revision (ast_read_seconds) {warm['ast_read_seconds'] * 1000.0:.3f} ms")
    print(f"  cache identity status probe {cache_status_seconds * 1000.0:.3f} ms")
    print(f"  source proof build {source_proof_seconds * 1000.0:.3f} ms (files={source_files}, bytes={source_bytes})")


def _collect_profile_metrics(
    roots: list[Path],
    targets: tuple[str, ...] | None,
    cache_dir: Path,
    *,
    workers: int,
    repeats: int,
    decode_repeats: int,
) -> tuple[LoadStats, list[LoadStats], ASTCacheProfile, float, tuple[float, int, int]] | None:
    cold_project = SattLineProject.load(
        roots,
        LoadMode.DRAFT,
        targets,
        cache_dir=cache_dir,
        workers=workers,
    )
    cold = cold_project.load_stats
    warm_rows: list[LoadStats] = []
    warm_project = cold_project
    for _ in range(repeats):
        warm_project = SattLineProject.load(
            roots,
            LoadMode.DRAFT,
            targets,
            cache_dir=cache_dir,
            workers=workers,
        )
        warm_rows.append(warm_project.load_stats)
    cache = FileASTCache(cache_dir, read_only=True)
    try:
        if not cache.enabled:
            print("profile-cache: parser cache is not usable", file=sys.stderr)
            return None
        profile = cache.profile_entries(repeats=decode_repeats)
    finally:
        cache.close()
    cache_status_seconds = _measure_cache_status(cache_dir, repeats=repeats)
    source_proof = _measure_source_proofs(warm_project, repeats=repeats)
    return cold, warm_rows, profile, cache_status_seconds, source_proof


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", nargs="*", type=Path, help="project root directories to load")
    parser.add_argument("--fixture", action="store_true", help="generate the deterministic synthetic project")
    parser.add_argument("--target", action="append", default=[], help="target name (repeatable; default discovers)")
    parser.add_argument("--repeat", type=int, default=5, help="warm loads and proof probes to measure")
    parser.add_argument("--decode-repeats", type=int, default=20, help="decode profile passes over cache entries")
    parser.add_argument("--workers", type=int, default=1, help="parser parse workers")
    args = parser.parse_args(argv)
    if args.repeat <= 0:
        parser.error("--repeat must be a positive integer")
    if args.decode_repeats <= 0:
        parser.error("--decode-repeats must be a positive integer")
    if args.workers <= 0:
        parser.error("--workers must be a positive integer")
    if args.fixture and args.roots:
        parser.error("pass project roots or --fixture, not both")
    if not args.fixture and not args.roots:
        parser.error("provide at least one project root or --fixture")
    print(
        f"environment: python={platform.python_version()} system={platform.system()} "
        f"release={platform.release()} machine={platform.machine()} cpu_count={os.cpu_count()}"
    )
    with tempfile.TemporaryDirectory(prefix="sattline-cache-profile-") as temp_text:
        temp = Path(temp_text)
        if args.fixture:
            fixture_root = temp / "fixture"
            _write_fixture(fixture_root)
            roots = [fixture_root]
            targets: tuple[str, ...] | None = tuple(args.target) if args.target else ("Main",)
            print(
                f"fixture: five-unit synthetic project "
                f"({_FIXTURE_VARIABLES} variables, {_FIXTURE_EQUATIONS} equations per unit)"
            )
        else:
            validated = _validated_roots(args.roots)
            if validated is None:
                return 1
            roots = validated
            targets = tuple(args.target) if args.target else None
        measured = _collect_profile_metrics(
            roots,
            targets,
            temp / "cache",
            workers=args.workers,
            repeats=args.repeat,
            decode_repeats=args.decode_repeats,
        )
        if measured is None:
            return 1
        cold, warm_rows, profile, cache_status_seconds, source_proof = measured
        warm_counters_rows = [_counter_values(row) for row in warm_rows]
        _report(
            cold,
            _median_stats(warm_rows),
            _counter_values(cold),
            _median_counters(warm_counters_rows),
            profile,
            repeats=args.repeat,
            decode_repeats=args.decode_repeats,
            cache_status_seconds=cache_status_seconds,
            source_proof=source_proof,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
