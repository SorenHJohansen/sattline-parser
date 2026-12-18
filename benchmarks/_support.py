"""Deterministic synthetic inputs, metric recording, and subprocess helpers."""

from __future__ import annotations

import gc
import json
import os
import subprocess
import sys
import types
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypeGuard

from benchmarks.compare_baseline import JsonObject, JsonValue, collect_environment

_REPO_ROOT = Path(__file__).resolve().parents[1]
_HEADER_TEMPLATE = (
    '"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-04-23-12:00:00.000, name: {name}"\n'
)
_HEADER_PREFIX = (
    _HEADER_TEMPLATE.format(name="{name}")
    + "BasePicture Invocation\n"
    + "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
    + "    ) : MODULEDEFINITION DateCode_ 1\n"
)


class Benchmark(Protocol):
    """The subset of the pytest-benchmark fixture used by these modules."""

    def __call__[T](self, function: Callable[..., T], *args: object, **kwargs: object) -> T: ...

    def pedantic[T](
        self,
        target: Callable[..., T],
        *,
        args: tuple[object, ...] = (),
        kwargs: dict[str, object] | None = None,
        setup: Callable[[], object] | None = None,
        teardown: Callable[..., object] | None = None,
        rounds: int = 1,
        warmup_rounds: int = 0,
        iterations: int = 1,
    ) -> T: ...


@dataclass(frozen=True, slots=True)
class RecordedMetric:
    """One deterministic measurement stored in the metrics JSON report."""

    value: int
    unit: str
    description: str

    def to_json(self) -> JsonObject:
        return {"value": self.value, "unit": self.unit, "description": self.description}


class MetricRecorder:
    """Collect deterministic size, object, payload, and import-count metrics."""

    def __init__(self) -> None:
        self._metrics: dict[str, RecordedMetric] = {}

    def record(self, name: str, value: int, *, unit: str, description: str) -> None:
        if not name or not unit:
            raise ValueError("metric name and unit must not be empty")
        if value < 0:
            raise ValueError(f"{name}: metric value must be non-negative")
        if name in self._metrics:
            raise ValueError(f"{name}: duplicate metric")
        self._metrics[name] = RecordedMetric(value=value, unit=unit, description=description)

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._metrics))

    def to_json(self) -> JsonObject:
        metrics: JsonObject = {}
        for name in sorted(self._metrics):
            metrics[name] = self._metrics[name].to_json()
        return {
            "schema_version": 1,
            "environment": collect_environment(),
            "metrics": metrics,
        }

    def write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        document: Mapping[str, object] = self.to_json()
        encoded = json.dumps(_json_document(document), indent=2, sort_keys=True)
        path.write_text(encoded + "\n", encoding="utf-8")


def _json_document(document: Mapping[str, object]) -> JsonObject:
    result: JsonObject = {}
    for key, value in document.items():
        result[key] = _json_value(value, path=key)
    return result


def _is_object_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, Mapping)


def _is_object_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _json_value(value: object, *, path: str) -> JsonValue:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if _is_object_mapping(value):
        mapped: JsonObject = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{path}: expected string key")
            mapped[key] = _json_value(item, path=f"{path}.{key}")
        return mapped
    if _is_object_list(value):
        return [_json_value(item, path=f"{path}[{index}]") for index, item in enumerate(value)]
    raise ValueError(f"{path}: unsupported JSON value {type(value).__name__}")


def header(name: str) -> str:
    return _HEADER_TEMPLATE.format(name=name)


def minimal_source(name: str = "Main") -> str:
    return (
        header(name)
        + "BasePicture Invocation\n"
        + "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        + "    ) : MODULEDEFINITION DateCode_ 1\n"
        + "ModuleDef\n"
        + "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "ENDDEF (*BasePicture*);\n"
    )


def synthetic_source(name: str = "Main", *, variable_count: int = 40, equation_count: int = 40) -> str:
    """A deterministic unit with local declarations and equation assignments."""
    if variable_count < 2:
        raise ValueError("variable_count must be at least 2")
    variables = "".join(f"   Value{index}: integer := 0;\n" for index in range(variable_count))
    equations = "".join(
        f"      Value{index % variable_count} = Abs(Value{(index + 1) % variable_count});\n"
        for index in range(equation_count)
    )
    return (
        header(name)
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


def repeated_instances_source(name: str = "Main", *, instance_count: int = 48) -> str:
    """One module type instantiated many times with distinct instance paths."""
    instances = "".join(
        f"   Inst{index} Invocation ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4 ) : Child ( P => Value );\n"
        for index in range(instance_count)
    )
    return (
        header(name)
        + "BasePicture Invocation\n"
        + "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        + "    ) : MODULEDEFINITION DateCode_ 1\n"
        + "TYPEDEFINITIONS\n"
        + "   Child = MODULEDEFINITION DateCode_ 1\n"
        + "   MODULEPARAMETERS\n"
        + "      P: integer;\n"
        + "   LOCALVARIABLES\n"
        + "      Local: integer := 0;\n"
        + "   ModuleDef\n"
        + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "   ModuleCode\n"
        + "   EQUATIONBLOCK Child COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        + "      Local = Abs(P);\n"
        + "   ENDDEF (*Child*);\n"
        + "LOCALVARIABLES\n"
        + "   Value: integer := 0;\n"
        + "SUBMODULES\n"
        + instances
        + "ModuleDef\n"
        + "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "ENDDEF (*BasePicture*);\n"
    )


def alias_chain_source(name: str = "Main", *, depth: int = 24) -> str:
    """A chain of module types forwarding one formal parameter through *depth* scopes."""
    if depth < 2:
        raise ValueError("depth must be at least 2")
    blocks: list[str] = []
    for index in range(depth):
        submodules = ""
        if index > 0:
            submodules = (
                "   SUBMODULES\n"
                f"      Child Invocation ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4 ) : Type{index - 1} ( Port => Port );\n"
            )
        blocks.append(
            f"   Type{index} = MODULEDEFINITION DateCode_ {index + 1}\n"
            "   MODULEPARAMETERS\n"
            "      Port: integer;\n"
            "   LOCALVARIABLES\n"
            "      Out: integer := 0;\n"
            + submodules
            + "   ModuleDef\n"
            + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            + "   ModuleCode\n"
            + f"   EQUATIONBLOCK Eq{index} COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
            + "      Out = Abs(Port);\n"
            + f"   ENDDEF (*Type{index}*);\n"
        )
    return (
        header(name)
        + "BasePicture Invocation\n"
        + "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        + "    ) : MODULEDEFINITION DateCode_ 1\n"
        + "TYPEDEFINITIONS\n"
        + "".join(blocks)
        + "LOCALVARIABLES\n"
        + "   Root: integer := 0;\n"
        + "SUBMODULES\n"
        + f"   Inst Invocation ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4 ) : Type{depth - 1} ( Port => Root );\n"
        + "ModuleDef\n"
        + "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "ModuleCode\n"
        + "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        + "      Root = Abs(Root);\n"
        + "ENDDEF (*BasePicture*);\n"
    )


def large_graphics_text(record_count: int = 80) -> str:
    """A synthetic graphics companion with *record_count* picture display records."""
    lines = ['" Syntax version 2.23, date: 2026-01-02-03:04:05.000 N "', ""]
    for index in range(record_count):
        payload = f"Path{index:04d}"
        entries = (f"0 0 pic{index}.wmf", f"1 1 Var  Invalid  {len(payload)} {payload}")
        lines.extend(
            (
                " 5",
                " None  True  0.1 0.2",
                "  0.3 0.4",
                " 7",
                " 2",
                f" Var 0 8 Entry{index}  None -1     {len(entries)}",
                *entries,
                " 0 fallback.emf",
                " None  True",
                "t",
                "           0",
            )
        )
    return "\n".join(lines) + "\n"


def large_distribution_text(target_count: int = 300) -> str:
    """A synthetic distribution companion with *target_count* executing targets."""
    lines = [
        "DistributionData",
        ' ( Version "Distributiondata version 1.0" )',
        "SourceCodeSystems",
        " (  )",
        "ExecutingSystems",
        " (",
    ]
    for index in range(target_count):
        lines.extend(
            (
                " Controller",
                f'    ( Name "172.18.{index // 256}.{index % 256}"',
                "      Download ShortStopReconfig )",
            )
        )
    lines.extend((" )", ""))
    return "\n".join(lines)


def write_source(root: Path, name: str, source: str, *, dependencies: Sequence[str] = ()) -> Path:
    path = root / f"{name}.s"
    path.write_bytes(source.encode("cp1252"))
    if dependencies:
        (root / f"{name}.l").write_text("".join(f"{dependency}\n" for dependency in dependencies), encoding="utf-8")
    return path


def write_tree(root: Path, sources: Mapping[str, str], dependencies: Mapping[str, Sequence[str]] | None = None) -> None:
    root.mkdir(parents=True, exist_ok=True)
    deps: Mapping[str, Sequence[str]] = {} if dependencies is None else dependencies
    for name in sorted(sources):
        write_source(root, name, sources[name], dependencies=deps.get(name, ()))


def flat_project_sources(
    *,
    library_count: int = 5,
    variable_count: int = 8,
    equation_count: int = 8,
) -> tuple[dict[str, str], dict[str, tuple[str, ...]]]:
    libraries = [f"Lib{index}" for index in range(library_count)]
    sources = {
        name: synthetic_source(name, variable_count=variable_count, equation_count=equation_count) for name in libraries
    }
    sources["Main"] = synthetic_source(
        "Main",
        variable_count=variable_count,
        equation_count=equation_count,
    )
    return sources, {"Main": tuple(libraries)}


def object_graph_metrics(root: object) -> tuple[int, int]:
    """Count unique non-type objects reachable from *root* and their shallow byte size."""
    skip_types = (
        type,
        types.ModuleType,
        types.FunctionType,
        types.BuiltinFunctionType,
        types.MethodType,
    )
    seen: set[int] = set()
    stack: list[object] = [root]
    count = 0
    total_bytes = 0
    while stack:
        current = stack.pop()
        identity = id(current)
        if identity in seen:
            continue
        seen.add(identity)
        if isinstance(current, skip_types):
            continue
        count += 1
        total_bytes += sys.getsizeof(current)
        for referent in gc.get_referents(current):
            if id(referent) not in seen:
                stack.append(referent)
    return count, total_bytes


def cache_payload_bytes(entry_bytes: bytes) -> int:
    """Return the payload bytes after the signed envelope header of one cache entry."""
    magic_end = entry_bytes.find(b"\n")
    if magic_end < 0:
        raise ValueError("cache entry has no envelope magic line")
    offset = magic_end + 1
    offset += 64 + 1 + 64 + 1
    length_field = entry_bytes[offset : offset + 8]
    if len(length_field) != 8 or not length_field.isdigit():
        raise ValueError("cache entry has no valid header length")
    offset += 8
    header_length = int(length_field)
    payload_offset = offset + header_length
    if payload_offset > len(entry_bytes):
        raise ValueError("cache entry header extends past the entry")
    return len(entry_bytes) - payload_offset


def isolated_subprocess_env(tmp_dir: Path, *, cache_home: Path | None = None) -> dict[str, str]:
    """Environment with isolated temp/cache roots and no bytecode writes."""
    tmp_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(tmp_dir, 0o700)
    cache_root = cache_home if cache_home is not None else tmp_dir / "xdg-cache"
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(_REPO_ROOT / "src")
    env["TMPDIR"] = str(tmp_dir)
    env["TEMP"] = str(tmp_dir)
    env["TMP"] = str(tmp_dir)
    env["XDG_CACHE_HOME"] = str(cache_root)
    env.pop("PYTHONSTARTUP", None)
    return env


def run_python_probe(script: str, *, tmp_dir: Path, timeout: float = 30.0) -> str:
    """Run *script* in a fresh interpreter and return stdout."""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=isolated_subprocess_env(tmp_dir),
        cwd=_REPO_ROOT,
        check=False,
        timeout=timeout,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"fresh probe failed ({completed.returncode}): {completed.stderr}")
    return completed.stdout


def run_module_probe(
    arguments: Sequence[str], *, tmp_dir: Path, timeout: float = 30.0
) -> subprocess.CompletedProcess[str]:
    """Run ``python -m sattline_parser ...`` in a fresh interpreter."""
    return subprocess.run(
        [sys.executable, "-m", "sattline_parser", *arguments],
        capture_output=True,
        text=True,
        env=isolated_subprocess_env(tmp_dir),
        cwd=_REPO_ROOT,
        check=False,
        timeout=timeout,
    )


#: The source used by fresh-process probes is fixed and small enough to parse quickly.
FRESH_PROBE_SOURCE = synthetic_source("FreshProbe", variable_count=6, equation_count=6)
