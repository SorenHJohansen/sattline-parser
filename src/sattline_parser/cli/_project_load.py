"""Project-root and project-load flags shared by project-backed commands."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from sattline_parser.project import (
    LoadMode,
    LoadValidation,
    SattLineProject,
    TargetDiscoveryError,
    TargetLoadResult,
    code_ext_candidates,
    discover_targets,
    parse_search_path,
)

from ._errors import CliError
from ._text import sanitize_text
from .cmds._common import add_fail_on, bounded_positive_int

__all__ = ["add_project_load_flags", "load_project", "load_project_many"]

_MAX_DEFAULT_WORKERS = 8
_MAX_WORKERS = 32


def add_project_load_flags(parser: argparse.ArgumentParser) -> None:
    """Add the positional roots and project-load options of ``project``."""
    parser.add_argument(
        "root",
        metavar="ROOT",
        nargs="*",
        help="project root(s), in lookup order; earlier roots win",
    )
    parser.add_argument(
        "--mode",
        choices=("draft", "official"),
        default="draft",
        help="which artifacts to resolve (default: draft)",
    )
    parser.add_argument(
        "--strict",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "keep strict source selection: --no-strict lets official mode fall back to a "
            "draft .s body when no .x exists (default: strict)"
        ),
    )
    parser.add_argument(
        "--targets",
        metavar="A,B",
        help="only load these program names (default: every source under the roots)",
    )
    parser.add_argument(
        "--search-path",
        metavar="PATH",
        help=(
            "comma-separated roots, in lookup order (earlier wins); accepts backslashes, "
            "an alternative to the positional roots"
        ),
    )
    parser.add_argument(
        "--search-path-base",
        metavar="DIR",
        help="resolve relative --search-path entries under DIR",
    )
    parser.add_argument(
        "--cache-dir",
        metavar="DIR",
        help="parser cache directory (default: $XDG_CACHE_HOME/sattline-parser/project)",
    )
    parser.add_argument("--no-cache", action="store_true", help="bypass the parser caches")
    parser.add_argument(
        "--workers",
        type=bounded_positive_int(_MAX_WORKERS),
        metavar="N",
        default=_default_workers(),
        help=(
            "parse program bodies in N processes (default: %(default)s, at most "
            f"{_MAX_WORKERS}; 1 parses in this process)"
        ),
    )
    parser.add_argument(
        "--validate",
        choices=("invoked", "full", "none"),
        default="invoked",
        help=(
            "always bind type references in all loaded files; also validate the selected programs "
            "and invoked module types (default), all loaded programs, or no additional code"
        ),
    )
    add_fail_on(parser)


def _load_request(args: argparse.Namespace) -> tuple[Sequence[Path], LoadMode, tuple[str, ...]]:
    roots = _roots(args)
    for root in roots:
        try:
            present = root.exists()
            is_dir = root.is_dir()
        except OSError as exc:
            raise CliError(f"cannot read {root}: {exc.strerror or exc}") from exc
        if not present:
            raise CliError(f"cannot read {root}: no such file or directory")
        if not is_dir:
            raise CliError(f"cannot read {root}: not a directory")
    mode = LoadMode(args.mode)
    requested = _parse_targets(args.targets)
    if requested is not None:
        targets = requested
    else:
        try:
            targets = discover_targets(roots, mode=mode, strict=args.strict)
        except TargetDiscoveryError as exc:
            raise CliError(str(exc)) from exc
    if not targets:
        roots_text = " ".join(str(root) for root in roots)
        expected = ", ".join(code_ext_candidates(mode, strict=args.strict))
        message = (
            f"no source files directly under {roots_text} for mode {args.mode} "
            f"(expected {expected}); pass each library directory as a root"
        )
        if mode is LoadMode.OFFICIAL:
            message += "; use --mode draft to read .s sources"
        raise CliError(message)
    return roots, mode, targets


def load_project(
    args: argparse.Namespace,
    *,
    validate: LoadValidation | None = None,
    load_graphics: bool = True,
    load_distribution: bool = True,
) -> SattLineProject:
    """Load the project requested by parsed CLI arguments.

    ``validate`` overrides the shared ``--validate`` flag for commands whose
    output never includes validation findings. ``load_graphics`` and
    ``load_distribution`` let commands whose output never exposes those
    companions skip reading and parsing their contents.
    """
    roots, mode, targets = _load_request(args)
    return SattLineProject.load(
        roots,
        mode=mode,
        targets=targets,
        debug=_debug_sink if args.debug else None,
        cache_dir=_cache_dir(args),
        validate=LoadValidation(args.validate) if validate is None else validate,
        workers=args.workers,
        strict=args.strict,
        load_graphics=load_graphics,
        load_distribution=load_distribution,
    )


def load_project_many(args: argparse.Namespace) -> dict[str, TargetLoadResult]:
    """Load each requested target independently, retaining successful targets."""
    roots, mode, targets = _load_request(args)
    return SattLineProject.load_many(
        roots,
        mode,
        targets,
        debug=_debug_sink if args.debug else None,
        cache_dir=_cache_dir(args),
        validate=LoadValidation(args.validate),
        workers=args.workers,
        strict=args.strict,
    )


def _debug_sink(message: str) -> None:
    print(f"debug: {sanitize_text(message)}", file=sys.stderr)


def _roots(args: argparse.Namespace) -> list[Path]:
    if args.search_path is not None and args.root:
        raise CliError("use either ROOT... or --search-path, not both")
    if args.search_path_base is not None and args.search_path is None:
        raise CliError("--search-path-base requires --search-path")
    if args.search_path is not None:
        base = Path(args.search_path_base) if args.search_path_base else None
        try:
            return list(parse_search_path(args.search_path, base=base))
        except ValueError as exc:
            raise CliError(str(exc)) from exc
    if not args.root:
        raise CliError("expected at least one root, or --search-path")
    return [Path(root) for root in args.root]


def _parse_targets(value: str | None) -> tuple[str, ...] | None:
    if value is None:
        return None
    names = tuple(part.strip() for part in value.split(",") if part.strip())
    if not names:
        raise CliError("--targets requires at least one program name")
    return names


def _cache_dir(args: argparse.Namespace) -> Path | None:
    if args.no_cache:
        return None
    if args.cache_dir:
        return Path(args.cache_dir)
    return _default_cache_dir()


def _default_cache_dir() -> Path | None:
    base = os.environ.get("XDG_CACHE_HOME")
    if base:
        candidate = Path(base)
        return candidate / "sattline-parser" / "project" if candidate.is_absolute() else None
    try:
        return Path.home() / ".cache" / "sattline-parser" / "project"
    except RuntimeError:
        return None


def _default_workers() -> int:
    return max(1, min(_MAX_DEFAULT_WORKERS, os.cpu_count() or 1))
