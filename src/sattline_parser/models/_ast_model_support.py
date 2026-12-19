from __future__ import annotations

import textwrap
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from .ast_model import (
        BasePicture,
        CodeComment,
        CodeItem,
        DataType,
        Equation,
        FrameModule,
        GraphObject,
        InteractObject,
        ModuleCode,
        ModuleSection,
        ModuleTypeDef,
        ModuleTypeInstance,
        ParameterMapping,
        SFCBodyItem,
        SingleModule,
        Variable,
    )
    from .ast_model import (
        Sequence as ModelSequence,
    )

#: Values a variable init or parameter-mapping source can hold: a literal, a
#: boolean, or a parsed ``time_value`` mapping. The mapping is read-only once
#: the tree is frozen, so a reader accepts any ``Mapping`` rather than a dict.
type InitValue = bool | int | float | str | Mapping[str, str | None]


def variable_list() -> list[Variable]:
    return []


def graph_object_list() -> list[GraphObject]:
    return []


def interact_object_list() -> list[InteractObject]:
    return []


def code_comment_list() -> list[CodeComment]:
    return []


def code_item_list() -> list[CodeItem]:
    return []


def sfc_body_list() -> list[SFCBodyItem]:
    return []


def submodule_list() -> list[SingleModule | FrameModule | ModuleTypeInstance]:
    return []


def parameter_mapping_list() -> list[ParameterMapping]:
    return []


def datatype_def_list() -> list[DataType]:
    return []


def moduletype_def_list() -> list[ModuleTypeDef]:
    return []


def module_section_list() -> list[ModuleSection]:
    return []


def module_declaration_list() -> list[DataType | ModuleTypeDef]:
    return []


def _size_suffix(size: object) -> str:
    return f" with size {size}" if size is not None else ""


class _FormatterOps(NamedTuple):
    format_list: Callable[[Sequence[object]], str]
    format_optional: Callable[[object], str]
    format_expr: Callable[[object], str]
    format_seq_nodes: Callable[[Sequence[object]], str]


def _formatter_ops() -> _FormatterOps:
    # Imported at call time: ``formatting`` imports the model expression nodes,
    # so a module-level import here would make the model and formatting layers
    # mutually dependent. These renderers only run from ``__str__``.
    from ..formatting.formatter import format_expr, format_list, format_optional, format_seq_nodes  # noqa: PLC0415

    return _FormatterOps(
        format_list=format_list,
        format_optional=format_optional,
        format_expr=format_expr,
        format_seq_nodes=format_seq_nodes,
    )


def render_datatype(datatype: DataType) -> str:
    ops = _formatter_ops()
    lines = [
        f"Name       : {datatype.name!r}",
        f"Description: {datatype.description!r}",
        f"Datecode   : {datatype.datecode!r}",
        f"OriginFile : {datatype.origin_file!r}",
        f"OriginLib  : {datatype.origin_lib!r}",
        f"Variables in datatype   : {ops.format_list(datatype.var_list)}",
    ]
    return "Datatype{\n" + textwrap.indent("\n".join(lines), "    ") + "}"


def render_sequence(sequence: ModelSequence) -> str:
    ops = _formatter_ops()
    return (
        f"Sequence(name={sequence.name}, pos={sequence.position}, "
        f"type={sequence.type}, control={sequence.seqcontrol}, timer={sequence.seqtimer},\n"
        f"    code={ops.format_list(sequence.code)})"
    )


def render_equation(equation: Equation) -> str:
    ops = _formatter_ops()
    return f"Equation(name={equation.name}, pos={equation.position},\n    code={ops.format_list(equation.code)})"


def render_module_code(module_code: ModuleCode) -> str:
    ops = _formatter_ops()
    seq_lines: list[str] = []
    if module_code.sequences:
        for sequence in module_code.sequences:
            size_str = _size_suffix(sequence.size)
            seq_lines.append(
                f"Sequence {sequence.name!r} at {sequence.position}{size_str} (type={sequence.type})\n"
                f"    Code:\n" + textwrap.indent(ops.format_seq_nodes(sequence.code), "        ")
            )
    else:
        seq_lines.append("No sequences")

    eq_lines: list[str] = []
    if module_code.equationblocks:
        for equation in module_code.equationblocks:
            pretty_code = [ops.format_expr(statement) for statement in equation.code]
            size_str = _size_suffix(equation.size)
            eq_lines.append(
                f"EquationBlock name={equation.name!r} at {equation.position}{size_str}\n"
                f"    Code:\n" + textwrap.indent("\n".join(pretty_code), "        ")
            )

    return (
        "ModuleCode{\n"
        + textwrap.indent("Sequences:\n" + textwrap.indent("\n\n".join(seq_lines), "    "), "    ")
        + "\n\n"
        + textwrap.indent("Equation blocks:\n" + textwrap.indent("\n\n".join(eq_lines), "    "), "    ")
        + "\n}"
    )


def render_single_module(module: SingleModule) -> str:
    ops = _formatter_ops()
    lines = [
        f"Name            : {module.header.name!r}",
        f"Enable          : {module.header.enable}",
        f"Invoke_coord    : {module.header.invoke_coord!r}",
        f"Datecode        : {module.datecode!r}",
        f"Moduleparameters: {ops.format_list(module.moduleparameters)}",
        f"Localvariables  : {ops.format_list(module.localvariables)}",
        f"Submodules      : {ops.format_list(module.submodules)}",
        f"ModuleDef       : {ops.format_optional(module.moduledef)}",
        f"ModuleCode      : {ops.format_optional(module.modulecode)}",
        f"ParameterMappings: {ops.format_list(module.parametermappings)}",
    ]
    return "SingleModule{\n" + textwrap.indent("\n".join(lines), "    ") + "}"


def render_frame_module(module: FrameModule) -> str:
    ops = _formatter_ops()
    lines = [
        f"Name         : {module.header.name!r}",
        f"Enable       : {module.header.enable}",
        f"Invoke_coord : {module.header.invoke_coord!r}",
        f"Datecode     : {module.datecode!r}",
        f"Submodules   : {ops.format_list(module.submodules)}",
        f"ModuleDef    : {ops.format_optional(module.moduledef)}",
        f"ModuleCode   : {ops.format_optional(module.modulecode)}",
    ]
    return "FrameModule{\n" + textwrap.indent("\n".join(lines), "    ") + "}"


def render_moduletype_instance(instance: ModuleTypeInstance) -> str:
    ops = _formatter_ops()
    lines = [
        f"Name             : {instance.header.name!r}",
        f"Enable           : {instance.header.enable}",
        f"Enable_tail      : {instance.header.enable_tail}",
        f"Invoke_coord     : {instance.header.invoke_coord!r}",
        f"ModuleTypeName   : {instance.moduletype_name!r}",
        f"ParameterMappings: {ops.format_list(instance.parametermappings)}",
    ]
    return "ModuleTypeInstance{\n" + textwrap.indent("\n".join(lines), "    ") + "}"


def render_moduletype_def(moduletype: ModuleTypeDef) -> str:
    ops = _formatter_ops()
    lines = [
        f"Name            : {moduletype.name!r}",
        f"Datecode        : {moduletype.datecode!r}",
        f"OriginFile      : {moduletype.origin_file!r}",
        f"OriginLib       : {moduletype.origin_lib!r}",
        f"Moduleparameters: {ops.format_list(moduletype.moduleparameters)}",
        f"Localvariables  : {ops.format_list(moduletype.localvariables)}",
        f"Submodules      : {ops.format_list(moduletype.submodules)}",
        f"ModuleDef       : {ops.format_optional(moduletype.moduledef)}",
        f"ModuleCode      : {ops.format_optional(moduletype.modulecode)}",
    ]
    return "ModuleType{\n" + textwrap.indent("\n".join(lines), "    ") + "}"


def render_base_picture(base_picture: BasePicture) -> str:
    ops = _formatter_ops()
    lines = [
        f"Name: {base_picture.name!r}\n"
        f"Position: {base_picture.position!r}\n\n"
        f"TYPEDEFINITIONS (Records): {ops.format_list(base_picture.datatype_defs)}\n\n"
        f"TYPEDEFINITIONS (Modules): {ops.format_list(base_picture.moduletype_defs)}\n"
        f"Moduleparameters: {ops.format_list(base_picture.moduleparameters)}\n"
        f"Localvariables: {ops.format_list(base_picture.localvariables)}\n\n"
        f"Submodules: {ops.format_list(base_picture.submodules)}\n\n"
        f"ModuleDef: {ops.format_optional(base_picture.moduledef)}\n\n"
        f"ModuleCode: {ops.format_optional(base_picture.modulecode)}\n\n"
    ]
    return "BasePicture{\n" + textwrap.indent("\n  ".join(lines), "    ") + "}"
