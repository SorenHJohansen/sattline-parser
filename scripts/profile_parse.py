"""Profile the SattLine parse pipeline on real files.

Drives the parser pipeline stage-by-stage on one or more source files and
reports per-stage wall time (and optionally memory), so hotspots can be
attributed to I/O, preprocessing, the Lark parse, source remapping, or the
SLTransformer.

Usage:
    python scripts/profile_parse.py PATH [PATH ...] [--repeat N] [--memory]
    python scripts/profile_parse.py PATH --profile out.prof

Stages mirror ``parse_source_file`` (api.py): decode -> preprocess -> parse ->
remap -> transform. The Lark parser is built once and reused across repeats so
grammar-compile time is never counted.
"""

from __future__ import annotations

import argparse
import cProfile
import pstats
import statistics
import sys
import time
import tracemalloc
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
sys.path.insert(0, str(_SRC))

from lark import Token, Tree  # noqa: E402

from sattline_parser import api  # noqa: E402
from sattline_parser.preprocessing import decode_coded_stream, is_coded, preprocess_source  # noqa: E402
from sattline_parser.source_document import SourceDocument, remap_tree_to_original  # noqa: E402
from sattline_parser.transformer.sl_transformer import SLTransformer  # noqa: E402

STAGE_NAMES = ("read_decode", "preprocess", "parse", "remap", "transform", "total")


class _TextParser(Protocol):
    """The slice of ``Lark`` this script uses.

    Lark's ``LarkInput`` alias leaves its text type parameter unresolved, so
    strict mode sees ``Lark.parse`` as partially unknown. This protocol pins the
    call shape the profiler actually uses.
    """

    def parse(self, text: str) -> Tree[Token]: ...


def _load_text(path: Path) -> str:
    """Mirror parse_source_file's decode path: coded bytes or text fallback."""
    raw = path.read_bytes()
    if is_coded(raw):
        return decode_coded_stream(raw)
    return api.read_text_cp1252(path)


def _timed(fn: Callable[[], object]) -> float:
    start = time.perf_counter()
    fn()
    return time.perf_counter() - start


def _profile_once(path: Path, parser: _TextParser) -> tuple[dict[str, float], int]:
    """Run a single staged pass and return per-stage seconds and source length."""
    results: dict[str, float] = {}
    started = time.perf_counter()
    loaded: dict[str, str] = {}

    def do_read() -> None:
        loaded["text"] = _load_text(path)

    results["read_decode"] = _timed(do_read)
    text = loaded["text"]

    doc: SourceDocument | None = None
    tree: Tree[Token] | None = None
    transformer = SLTransformer()

    def do_preprocess() -> None:
        nonlocal doc
        doc = preprocess_source(text)

    def do_parse() -> None:
        nonlocal tree
        if doc is None:
            raise RuntimeError("parse stage requires a preprocessed document")
        tree = parser.parse(doc.normalized_text)

    def do_remap() -> None:
        if doc is None or tree is None:
            raise RuntimeError("remap stage requires a preprocessed document and parsed tree")
        remap_tree_to_original(tree, doc)

    def do_transform() -> None:
        if tree is None:
            raise RuntimeError("transform stage requires a parsed tree")
        transformer.transform(tree)

    results["preprocess"] = _timed(do_preprocess)
    results["parse"] = _timed(do_parse)
    results["remap"] = _timed(do_remap)
    results["transform"] = _timed(do_transform)
    results["total"] = time.perf_counter() - started
    return results, len(text)


def _profile_file(
    path: Path,
    parser: _TextParser,
    *,
    repeat: int,
    memory: bool,
) -> tuple[dict[str, list[float]], int]:
    collected: dict[str, list[float]] = {name: [] for name in STAGE_NAMES}
    text_length = 0

    for _ in range(repeat):
        res, text_length = _profile_once(path, parser)
        for stage in STAGE_NAMES:
            collected[stage].append(res[stage])

    if memory:
        tracemalloc.start()
        try:
            _profile_once(path, parser)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        collected["_peak_memory"] = [float(peak)]

    return collected, text_length


def _fmt_seconds(value: float) -> str:
    if value >= 60:
        return f"{value / 60:.1f}m"
    return f"{value:.3f}s"


def _report(path: Path, collected: dict[str, list[float]], text_length: int) -> None:
    print(f"\n== {path} ({text_length * 1e-6:.1f} MB) ==")
    header = f"{'stage':<14}{'min':>12}{'median':>12}{'share(med)':>12}"
    print(header)
    print("-" * len(header))
    total_med = statistics.median(collected["total"])
    for name in STAGE_NAMES:
        if name == "total":
            continue
        values = collected[name]
        med = statistics.median(values)
        share = f"{med / total_med * 100:.1f}%" if total_med else "-"
        print(f"{name:<14}{_fmt_seconds(min(values)):>12}{_fmt_seconds(med):>12}{share:>12}")
    print(f"{'total':<14}{_fmt_seconds(min(collected['total'])):>12}{_fmt_seconds(total_med):>12}")
    if "_peak_memory" in collected:
        peak = max(collected["_peak_memory"])
        print(f"peak memory: {peak / 1e6:.1f} MB")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path, help="source files to profile")
    parser.add_argument("--repeat", type=int, default=3, help="timing repeats per file")
    parser.add_argument("--memory", action="store_true", help="track peak memory (tracemalloc)")
    parser.add_argument("--profile", type=Path, default=None, help="dump a cProfile pstats file of the full pipeline")
    args = parser.parse_args(argv)

    if args.repeat <= 0:
        parser.error("--repeat must be a positive integer")

    paths: list[Path] = []
    for path in args.paths:
        if not path.is_file():
            print(f"skip: {path} is not a file")
            continue
        paths.append(path)
    if not paths:
        print("profile: no input files", file=sys.stderr)
        return 1

    build_start = time.perf_counter()
    text_parser = api.build_lark_parser()
    print(f"lark parser built in {time.perf_counter() - build_start:.3f}s (not counted in stages)")

    if args.profile is not None:
        profiler = cProfile.Profile()
        profiler.enable()
        for path in paths:
            _profile_once(path, text_parser)
        profiler.disable()
        args.profile.parent.mkdir(parents=True, exist_ok=True)
        profiler.dump_stats(str(args.profile))
        pstats.Stats(str(args.profile)).sort_stats("cumulative").print_stats(30)
        return 0

    for path in paths:
        collected, text_length = _profile_file(path, text_parser, repeat=args.repeat, memory=args.memory)
        _report(path, collected, text_length)
    return 0


if __name__ == "__main__":
    sys.exit(main())
