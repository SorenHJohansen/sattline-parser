"""``sattline completion``: print a static shell completion script."""

from __future__ import annotations

import argparse
from importlib import import_module

from .._exit import ExitCode
from .._metadata import COMMAND_SPECS, SubparserRegistry

__all__ = ["SHELLS", "generate_completion", "register", "run"]

SHELLS = ("bash", "zsh", "fish")


class _SingleCommandRegistry:
    def __init__(self, parser: argparse.ArgumentParser) -> None:
        self._parser = parser

    def add_parser(self, *_args: object, **_kwargs: object) -> argparse.ArgumentParser:
        return self._parser


def _command_parser(name: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=f"sattline {name}", add_help=False)
    registry: SubparserRegistry = _SingleCommandRegistry(parser)
    module = import_module(f"{__package__}.{name}")
    module.register(registry)
    return parser


def _options(parser: argparse.ArgumentParser) -> tuple[str, ...]:
    return tuple(sorted({option for action in parser._actions for option in action.option_strings}))


def _choices(parser: argparse.ArgumentParser) -> dict[str, tuple[str, ...]]:
    result: dict[str, tuple[str, ...]] = {}
    for action in parser._actions:
        if action.option_strings and action.choices is not None:
            values = tuple(str(choice) for choice in action.choices)
            for option in action.option_strings:
                result[option] = values
    return result


def _bash() -> str:
    commands = " ".join(spec.name for spec in COMMAND_SPECS)
    lines = [
        "_sattline_complete() {",
        "  local cur prev cmd",
        '  cur="${COMP_WORDS[COMP_CWORD]}"',
        '  prev="${COMP_WORDS[COMP_CWORD-1]}"',
        "  if [[ ${COMP_CWORD} -eq 1 ]]; then",
        f'    COMPREPLY=( $(compgen -W "{commands}" -- "$cur") ); return 0',
        "  fi",
        '  cmd="${COMP_WORDS[1]}"',
        '  case "$cmd" in',
    ]
    for spec in COMMAND_SPECS:
        parser = _command_parser(spec.name)
        lines.append(f"    {spec.name})")
        choices = _choices(parser)
        for option, values in sorted(choices.items()):
            joined = " ".join(values)
            lines.append(
                f'      if [[ "$prev" == "{option}" ]]; then COMPREPLY=( $(compgen -W "{joined}" -- "$cur") ); return 0; fi'
            )
        options = " ".join(_options(parser))
        lines.append(f'      COMPREPLY=( $(compgen -W "{options}" -- "$cur") ) ;;')
    lines.extend(["  esac", "}", "complete -F _sattline_complete sattline"])
    return "\n".join(lines) + "\n"


def _zsh() -> str:
    commands = " ".join(spec.name for spec in COMMAND_SPECS)
    lines = [
        "#compdef sattline",
        "_sattline() {",
        "  local -a commands options",
        f"  commands=({commands})",
        "  if (( CURRENT == 2 )); then",
        "    _describe 'command' commands",
        "    return",
        "  fi",
        "  case $words[2] in",
    ]
    for spec in COMMAND_SPECS:
        parser = _command_parser(spec.name)
        options = " ".join(_options(parser))
        lines.append(f"    {spec.name}) options=({options}); _describe 'option' options ;;")
    lines.extend(["  esac", "}", "compdef _sattline sattline"])
    return "\n".join(lines) + "\n"


def _fish() -> str:
    lines = ["complete -c sattline -f"]
    for spec in COMMAND_SPECS:
        lines.append(f"complete -c sattline -n '__fish_use_subcommand' -a {spec.name}")
        parser = _command_parser(spec.name)
        for action in parser._actions:
            for option in action.option_strings:
                if option.startswith("--"):
                    suffix = ""
                    if action.choices is not None:
                        suffix = " -r -a '" + " ".join(str(choice) for choice in action.choices) + "'"
                    lines.append(
                        f"complete -c sattline -n '__fish_seen_subcommand_from {spec.name}' -l {option[2:]}{suffix}"
                    )
    return "\n".join(lines) + "\n"


def generate_completion(shell: str) -> str:
    """Return a static completion script for *shell* without loading a project."""
    if shell == "bash":
        return _bash()
    if shell == "zsh":
        return _zsh()
    if shell == "fish":
        return _fish()
    raise ValueError(f"unsupported shell {shell!r}; expected one of {', '.join(SHELLS)}")


def register(subparsers: SubparserRegistry) -> None:
    parser: argparse.ArgumentParser = subparsers.add_parser("completion", help="print a static shell completion script")
    parser.add_argument("shell", choices=SHELLS, help="shell dialect")
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    print(generate_completion(args.shell), end="")
    return int(ExitCode.OK)
