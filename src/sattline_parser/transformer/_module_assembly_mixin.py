"""Module body and normalization helpers for the SattLine transformer."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from copy import deepcopy
from dataclasses import dataclass
from typing import Literal, cast

from lark import Token, Tree
from lark.tree import Meta

from sattline_parser.grammar import constants as const
from sattline_parser.models._ast_model_support import InitValue
from sattline_parser.models.ast_model import (
    BasePicture,
    CodeComment,
    DataType,
    Equation,
    FrameModule,
    MappingSource,
    ModuleCode,
    ModuleDef,
    ModuleHeader,
    ModuleSection,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    Sequence,
    SingleModule,
    SourceSpan,
    Variable,
    VarRef,
)
from sattline_parser.models.identifiers import IdentifierSegment

from ._module_shared import (
    GLOBAL_KEYWORD,
    GlobalKeyword,
    GroupConnInfo,
    ModuleInvocation,
    PrivateMarker,
    TransformerItem,
    TransformerTree,
    flatten_items,
    is_item_list,
    is_object_tuple,
    is_time_value_mapping,
    is_tree,
    meta_span,
    submodule_children,
    tree_children,
    v_args,
)
from ._tokens_mixin import DEFAULT_INIT, DURATION_VALUE_SENTINEL


@dataclass(frozen=True)
class _SectionFields:
    """The flattened fields aggregated from a module's ordered sections."""

    datatype_defs: list[DataType]
    moduletype_defs: list[ModuleTypeDef]
    moduleparameters: list[Variable]
    localvariables: list[Variable]
    submodules: list[ModuleInvocation]
    moduledef: ModuleDef | None
    modulecode: ModuleCode | None


def _iter_section_entries(items: Iterable[TransformerItem]) -> Iterator[TransformerItem]:
    """Yield module-body items in order, descending lists and body wrappers."""
    for item in items:
        if is_item_list(item):
            yield from _iter_section_entries(item)
        elif is_tree(item) and item.data in (
            const.TREE_TAG_BASE_MODULE_BODY,
            const.TREE_TAG_MODULE_BODY,
            const.TREE_TAG_MODULE_SECTIONS,
        ):
            yield from _iter_section_entries(tree_children(item))
        else:
            yield item


def _tree_variables(tree: TransformerTree) -> list[Variable]:
    return [child for child in tree_children(tree) if isinstance(child, Variable)]


def _declarations_kind(declarations: list[DataType | ModuleTypeDef]) -> Literal["record", "moduletype"] | None:
    """Return the homogeneous alternative a definitions list came from."""
    if not declarations:
        return None
    return "record" if isinstance(declarations[0], DataType) else "moduletype"


def _section_from_tree(tree: TransformerTree) -> ModuleSection | None:
    children = tree_children(tree)
    if tree.data == const.TREE_TAG_DATATYPE_LIST:
        record_declarations: list[DataType | ModuleTypeDef] = [
            child for child in children if isinstance(child, DataType)
        ]
        if not record_declarations:
            return None
        return ModuleSection(
            kind="definitions",
            definitions_kind="record",
            declarations=record_declarations,
        )
    if tree.data == const.TREE_TAG_MODULETYPE_LIST:
        moduletype_declarations: list[DataType | ModuleTypeDef] = [
            child for child in children if isinstance(child, ModuleTypeDef)
        ]
        if not moduletype_declarations:
            return None
        return ModuleSection(
            kind="definitions",
            definitions_kind="moduletype",
            declarations=moduletype_declarations,
        )
    if tree.data == const.GRAMMAR_VALUE_MODULEPARAMETERS:
        return ModuleSection(kind="moduleparameters", variables=_tree_variables(tree))
    if tree.data == const.GRAMMAR_VALUE_LOCALVARIABLES:
        return ModuleSection(kind="localvariables", variables=_tree_variables(tree))
    if tree.data == const.TREE_TAG_SUBMODULES:
        return ModuleSection(kind="submodules", submodules=submodule_children(children))
    return None


def _aggregate_sections(sections: list[ModuleSection]) -> _SectionFields:
    datatype_defs: list[DataType] = []
    moduletype_defs: list[ModuleTypeDef] = []
    moduleparameters: list[Variable] = []
    localvariables: list[Variable] = []
    submodules: list[ModuleInvocation] = []
    moduledef: ModuleDef | None = None
    modulecode_sections: list[ModuleCode | None] = []

    for section in sections:
        if section.kind == "definitions":
            for declaration in section.declarations:
                if isinstance(declaration, DataType):
                    datatype_defs.append(declaration)
                else:
                    moduletype_defs.append(declaration)
        elif section.kind == "moduleparameters":
            moduleparameters.extend(section.variables)
        elif section.kind == "localvariables":
            localvariables.extend(section.variables)
        elif section.kind == "submodules":
            submodules.extend(section.submodules)
        elif section.kind == "moduledef":
            if moduledef is None and section.moduledef is not None:
                moduledef = section.moduledef
        elif section.kind == "modulecode":
            modulecode_sections.append(section.modulecode)

    modulecode: ModuleCode | None = None
    if len(modulecode_sections) == 1 and modulecode_sections[0] is not None:
        modulecode = modulecode_sections[0]
    elif modulecode_sections:
        items: list[Sequence | Equation] = []
        sequences: list[Sequence] = []
        equations: list[Equation] = []
        for code in modulecode_sections:
            if code is None:
                continue
            if code.items:
                items.extend(code.items)
            if code.sequences:
                sequences.extend(code.sequences)
            if code.equationblocks:
                equations.extend(code.equationblocks)
        modulecode = ModuleCode(
            items=items if items else None,
            sequences=sequences if sequences else None,
            equationblocks=equations if equations else None,
        )

    return _SectionFields(
        datatype_defs=datatype_defs,
        moduletype_defs=moduletype_defs,
        moduleparameters=moduleparameters,
        localvariables=localvariables,
        submodules=submodules,
        moduledef=moduledef,
        modulecode=modulecode,
    )


def _is_quoted_identifier(spelling: str) -> bool:
    return len(spelling) >= 2 and spelling.startswith("'") and spelling.endswith("'")


_VARIABLE_MODIFIER_KEYWORDS: dict[str, str] = {
    const.GRAMMAR_VALUE_CONST_KW: "const",
    const.GRAMMAR_VALUE_STATE_KW: "state",
    const.GRAMMAR_VALUE_OPSAVE_KW: "opsave",
    const.GRAMMAR_VALUE_SECURE_KW: "secure",
}


def _scan_variable_modifiers(items: list[TransformerItem], idx: int) -> tuple[dict[str, bool], tuple[str, ...], int]:
    """Consume the Const/State/OpSave/Secure run after a datatype.

    Returns the per-attribute flags, the modifiers in SOURCE ORDER (the editor
    rejects ``OpSave State`` but compiles ``State OpSave``, so order carries
    information the flags cannot), and the index just past the run.
    """
    flags = dict.fromkeys(_VARIABLE_MODIFIER_KEYWORDS.values(), False)
    order: list[str] = []
    while idx < len(items):
        item = items[idx]
        if not isinstance(item, str):
            break
        attribute = _VARIABLE_MODIFIER_KEYWORDS.get(item)
        if attribute is None:
            # A bare string the grammar does not recognise ends the modifier run.
            break
        flags[attribute] = True
        order.append(attribute)
        idx += 1
    return flags, tuple(order), idx


class ModuleAssemblyMixin:
    """Mixin providing module body normalization and AST assembly methods."""

    def PRIVATE_KW(self, _: object) -> PrivateMarker:
        """Grammar PRIVATE_KW terminal -> private marker."""
        return PrivateMarker()

    def module_body(self, items: list[TransformerItem]) -> TransformerTree:
        """Grammar module_body -> Tree of ordered module sections."""
        return Tree[object](const.TREE_TAG_MODULE_BODY, items)

    def base_module_body(self, items: list[TransformerItem]) -> TransformerTree:
        """Grammar base_module_body -> Tree of ordered module sections."""
        return Tree[object](const.TREE_TAG_BASE_MODULE_BODY, items)

    @v_args(meta=True)
    def typedefinitions_section(self, meta: Meta, items: list[TransformerItem]) -> ModuleSection:
        """Grammar typedefinitions_section -> one homogeneous definitions section."""
        declarations: list[DataType | ModuleTypeDef] = []
        definitions_kind: Literal["record", "moduletype"] | None = None
        for item in items:
            if not is_tree(item):
                continue
            if item.data == const.TREE_TAG_DATATYPE_LIST:
                declarations.extend(child for child in tree_children(item) if isinstance(child, DataType))
                definitions_kind = "record"
            elif item.data == const.TREE_TAG_MODULETYPE_LIST:
                declarations.extend(child for child in tree_children(item) if isinstance(child, ModuleTypeDef))
                definitions_kind = "moduletype"
        return ModuleSection(
            kind="definitions",
            definitions_kind=definitions_kind,
            declarations=declarations,
            span=meta_span(meta),
        )

    @v_args(meta=True)
    def module_section(self, meta: Meta, items: list[TransformerItem]) -> ModuleSection:
        """Grammar module_section -> one ordered ``ModuleSection``."""
        span = meta_span(meta)
        for item in items:
            if isinstance(item, Token):
                continue
            if isinstance(item, ModuleSection):
                return ModuleSection(
                    kind=item.kind,
                    definitions_kind=item.definitions_kind,
                    declarations=item.declarations,
                    variables=item.variables,
                    submodules=item.submodules,
                    moduledef=item.moduledef,
                    modulecode=item.modulecode,
                    span=span if span is not None else item.span,
                )
            if isinstance(item, ModuleDef):
                return ModuleSection(kind="moduledef", moduledef=item, span=span)
            if isinstance(item, ModuleCode):
                return ModuleSection(kind="modulecode", modulecode=item, span=span)
            if is_tree(item):
                if item.data == const.GRAMMAR_VALUE_MODULEPARAMETERS:
                    return ModuleSection(kind="moduleparameters", variables=_tree_variables(item), span=span)
                if item.data == const.GRAMMAR_VALUE_LOCALVARIABLES:
                    return ModuleSection(kind="localvariables", variables=_tree_variables(item), span=span)
                if item.data == const.TREE_TAG_SUBMODULES:
                    return ModuleSection(
                        kind="submodules",
                        submodules=submodule_children(tree_children(item)),
                        span=span,
                    )
        raise ValueError(f"module_section unexpected item shape: {items!r}")

    def _sections_from_items(self, items: Iterable[TransformerItem]) -> list[ModuleSection]:
        sections: list[ModuleSection] = []
        pending_declarations: list[DataType | ModuleTypeDef] = []
        for item in _iter_section_entries(items):
            if isinstance(item, ModuleSection):
                if pending_declarations:
                    sections.append(
                        ModuleSection(
                            kind="definitions",
                            definitions_kind=_declarations_kind(pending_declarations),
                            declarations=pending_declarations,
                        )
                    )
                    pending_declarations = []
                sections.append(item)
            elif isinstance(item, (DataType, ModuleTypeDef)):
                pending_declarations.append(item)
            elif isinstance(item, ModuleDef):
                if pending_declarations:
                    sections.append(
                        ModuleSection(
                            kind="definitions",
                            definitions_kind=_declarations_kind(pending_declarations),
                            declarations=pending_declarations,
                        )
                    )
                    pending_declarations = []
                sections.append(ModuleSection(kind="moduledef", moduledef=item))
            elif isinstance(item, ModuleCode):
                if pending_declarations:
                    sections.append(
                        ModuleSection(
                            kind="definitions",
                            definitions_kind=_declarations_kind(pending_declarations),
                            declarations=pending_declarations,
                        )
                    )
                    pending_declarations = []
                sections.append(ModuleSection(kind="modulecode", modulecode=item))
            elif is_tree(item):
                section = _section_from_tree(item)
                if section is not None:
                    if pending_declarations:
                        sections.append(
                            ModuleSection(
                                kind="definitions",
                                definitions_kind=_declarations_kind(pending_declarations),
                                declarations=pending_declarations,
                            )
                        )
                        pending_declarations = []
                    sections.append(section)
        if pending_declarations:
            sections.append(
                ModuleSection(
                    kind="definitions",
                    definitions_kind=_declarations_kind(pending_declarations),
                    declarations=pending_declarations,
                )
            )
        return sections

    def base_picture_module(self, items: list[TransformerItem]) -> BasePicture:
        """Grammar base_picture_module -> BasePicture (root module with header + sections)."""
        if not items:
            raise ValueError("No items in base_picture_module")

        header_item = items[0]
        if not isinstance(header_item, ModuleHeader):
            raise ValueError("base_picture_module missing ModuleHeader")
        header = header_item
        scan_group_info: GroupConnInfo | None = None
        trailing_comments: list[CodeComment] = []
        datecode: int | None = None
        is_frame_module = False

        for it in flatten_items(items[1:]):
            if isinstance(it, CodeComment):
                trailing_comments.append(it)
            elif isinstance(it, GroupConnInfo):
                scan_group_info = it
            elif it is True:
                # The ``(Frame_Module)`` marker is the only bare ``True`` a
                # module body produces.
                is_frame_module = True
            elif isinstance(it, int) and not isinstance(it, bool) and datecode is None:
                datecode = it

        sections = self._sections_from_items(items[1:])
        fields = _aggregate_sections(sections)
        if scan_group_info:
            header.groupconn = scan_group_info.groupconn
            header.groupconn_global = scan_group_info.is_global

        return BasePicture(
            header=header,
            name="BasePicture",
            position=header.invoke_coord,
            datatype_defs=fields.datatype_defs,
            moduletype_defs=fields.moduletype_defs,
            moduleparameters=fields.moduleparameters,
            localvariables=fields.localvariables,
            submodules=fields.submodules,
            moduledef=fields.moduledef,
            modulecode=fields.modulecode,
            trailing_comments=trailing_comments,
            datecode=datecode,
            is_frame_module=is_frame_module,
            sections=sections,
        )

    def invocation_new_module(self, items: list[TransformerItem]) -> FrameModule | SingleModule:
        """Grammar invocation_new_module -> FrameModule or SingleModule."""
        header: ModuleHeader | None = None
        datecode: int | None = None
        param_mappings: list[ParameterMapping] = []
        scan_group_info: GroupConnInfo | None = None
        trailing_comments: list[CodeComment] = []
        is_frame_module = False

        for item in flatten_items(items):
            if isinstance(item, ModuleHeader) and header is None:
                header = item
            elif isinstance(item, CodeComment):
                trailing_comments.append(item)
            elif isinstance(item, int) and not isinstance(item, bool) and datecode is None:
                datecode = item
            elif item is True:
                is_frame_module = True
            elif isinstance(item, GroupConnInfo):
                scan_group_info = item
            elif is_tree(item) and item.data == const.TREE_TAG_MODULETYPE_PAR_LIST:
                param_mappings.extend([x for x in tree_children(item) if isinstance(x, ParameterMapping)])

        if not header:
            raise ValueError("Missing module header")

        sections = self._sections_from_items(items)
        fields = _aggregate_sections(sections)
        if scan_group_info:
            header.groupconn = scan_group_info.groupconn
            header.groupconn_global = scan_group_info.is_global

        if is_frame_module:
            return FrameModule(
                header=header,
                datecode=datecode,
                moduleparameters=fields.moduleparameters,
                localvariables=fields.localvariables,
                submodules=fields.submodules,
                moduledef=fields.moduledef,
                modulecode=fields.modulecode,
                parametermappings=param_mappings,
                trailing_comments=trailing_comments,
                sections=sections,
            )
        return SingleModule(
            header=header,
            datecode=datecode,
            moduleparameters=fields.moduleparameters,
            localvariables=fields.localvariables,
            submodules=fields.submodules,
            moduledef=fields.moduledef,
            modulecode=fields.modulecode,
            parametermappings=param_mappings,
            trailing_comments=trailing_comments,
            sections=sections,
        )

    def module_options(self, items: list[TransformerItem]) -> list[TransformerItem]:
        """Grammar module_options -> flat list of option payloads."""
        return [item for item in items if item is True or isinstance(item, GroupConnInfo)]

    def moduletype_options(self, items: list[TransformerItem]) -> list[TransformerItem]:
        """Grammar moduletype_options -> flat list of group connection payloads."""
        return [item for item in items if isinstance(item, GroupConnInfo)]

    def frame_module(self, _items: list[TransformerItem]) -> Literal[True]:
        """Grammar frame_module -> marker that selects a ``FrameModule``.

        The marker is a bare ``True``. The datecode collectors exclude booleans
        explicitly, so it can never be stored as a datecode.
        """
        return True

    def invocation_module_type(self, items: list[TransformerItem]) -> ModuleTypeInstance:
        """Grammar invocation_module_type -> ModuleTypeInstance (invocation of a module type)."""
        header: ModuleHeader | None = None
        param_mappings: list[ParameterMapping] = []
        moduletype_name: str | None = None

        for item in items:
            if isinstance(item, ModuleHeader):
                header = item
            elif isinstance(item, str) and moduletype_name is None:
                moduletype_name = item
            elif is_tree(item) and item.data == const.TREE_TAG_MODULETYPE_PAR_LIST:
                param_mappings.extend([x for x in tree_children(item) if isinstance(x, ParameterMapping)])

        if not header:
            raise ValueError("Missing module header")
        if not moduletype_name:
            raise ValueError("Missing module type name")

        return ModuleTypeInstance(
            header=header,
            moduletype_name=moduletype_name,
            parametermappings=param_mappings,
        )

    @v_args(meta=True)
    def variable_name(self, meta: Meta, children: list[TransformerItem]) -> VarRef:
        """Grammar variable_name -> VarRef with segments and optional state suffix."""
        segments: list[IdentifierSegment] = []
        state: str | None = None

        for child in children:
            if isinstance(child, Token):
                if child.type == const.KEY_NAME:
                    spelling = str(child)
                    segments.append(IdentifierSegment(spelling, _is_quoted_identifier(spelling)))
                elif child.type == const.KEY_STATE_SUFFIX:
                    state = child.value[1:].strip().lower()
            elif isinstance(child, str):
                segments.append(IdentifierSegment(child, _is_quoted_identifier(child)))

        segment_tuple = tuple(segments)
        return VarRef(
            name=".".join(segment.spelling for segment in segment_tuple),
            segments=segment_tuple,
            state=state,
            span=meta_span(meta),
        )

    @v_args(meta=True)
    def moduletype_definition(self, meta: Meta, items: list[TransformerItem]) -> ModuleTypeDef:
        """Grammar moduletype_definition -> ModuleTypeDef (named module type with datecode)."""
        datecode: int | None = None
        name: str | None = None
        scan_group_info: GroupConnInfo | None = None
        description_comments: list[CodeComment] = []
        trailing_comments: list[CodeComment] = []
        seen_enddef = False

        is_private = False

        for it in flatten_items(items):
            if isinstance(it, Token) and it.type == const.KEY_ENDDEF_KW:
                seen_enddef = True
                continue
            if isinstance(it, CodeComment):
                if seen_enddef:
                    trailing_comments.append(it)
                else:
                    description_comments.append(it)
                continue
            if isinstance(it, PrivateMarker):
                is_private = True
                continue
            if isinstance(it, str) and not isinstance(it, Token) and name is None:
                name = it
            elif isinstance(it, int) and not isinstance(it, bool) and datecode is None:
                datecode = it
            elif isinstance(it, GroupConnInfo):
                scan_group_info = it

        if name is None:
            raise ValueError("module type definition has no name; the source cannot be transformed")

        sections = self._sections_from_items(items)
        fields = _aggregate_sections(sections)
        moduletype = ModuleTypeDef(
            name=name,
            datecode=datecode,
            is_private=is_private,
            moduleparameters=fields.moduleparameters,
            localvariables=fields.localvariables,
            submodules=fields.submodules,
            moduledef=fields.moduledef,
            modulecode=fields.modulecode,
            declaration_span=meta_span(meta),
            description_comments=description_comments,
            trailing_comments=trailing_comments,
            sections=sections,
        )
        if scan_group_info:
            moduletype.groupconn = scan_group_info.groupconn
            moduletype.groupconn_global = scan_group_info.is_global
        return moduletype

    def moduletype_definitions(self, items: list[TransformerItem]) -> TransformerTree:
        """Grammar moduletype_definitions -> Tree of ModuleTypeDefs."""
        out: list[TransformerItem] = []
        for it in items:
            if isinstance(it, ModuleTypeDef):
                out.append(it)
            elif is_tree(it) and it.data == const.TREE_TAG_MODULETYPE_DEFINITION:
                for child in tree_children(it):
                    if isinstance(child, ModuleTypeDef):
                        out.append(child)
        return Tree[object](const.TREE_TAG_MODULETYPE_LIST, out)

    @v_args(meta=True)
    def moduletype_par_transfer(self, meta: Meta, items: list[TransformerItem]) -> ParameterMapping:
        """Grammar moduletype_par_transfer -> ParameterMapping (formal => source)."""
        if not items:
            raise ValueError("moduletype_par_transfer received empty items")

        idx = 0
        target_raw = items[idx]
        idx += 1

        if target_raw is None:
            raise ValueError("moduletype_par_transfer missing target variable_name")
        if isinstance(target_raw, VarRef):
            target_val: VarRef = target_raw
        elif isinstance(target_raw, str):
            target_val = VarRef(str(target_raw))
            if len(target_val.segments) != 1:
                raise ValueError(f"moduletype_par_transfer target must be one formal identifier; got: {target_raw!r}")
        else:
            raise ValueError(f"moduletype_par_transfer target must be a VarRef or NAME; got: {target_raw!r}")

        is_global = False
        if idx < len(items):
            global_raw = items[idx]
            # ``GLOBAL_KW`` has its own payload, so a boolean source value can
            # never be mistaken for the absent keyword.
            if isinstance(global_raw, GlobalKeyword):
                is_global = True
                idx += 1

        is_duration = False
        if idx < len(items) and items[idx] is DURATION_VALUE_SENTINEL:
            is_duration = True
            idx += 1

        source_literal: InitValue | None = None
        source_var: VarRef | None = None
        source_type: MappingSource = MappingSource.VALUE

        if idx < len(items):
            source = items[idx]
            if isinstance(source, VarRef):
                source_var = source
                source_type = MappingSource.VARIABLE
            elif isinstance(source, (int, float, str, bool)) or is_time_value_mapping(source):
                source_literal = source
                source_type = MappingSource.VALUE
            else:
                raise ValueError(f"moduletype_par_transfer unexpected source: {source!r}")

        return ParameterMapping(
            target=target_val,
            source_type=source_type,
            is_source_global=is_global,
            is_duration=is_duration,
            source=source_var,
            source_literal=source_literal,
            span=meta_span(meta),
        )

    def moduletype_par_list(self, items: list[TransformerItem]) -> TransformerTree:
        """Grammar moduletype_par_list -> Tree of ParameterMappings."""
        return Tree[object](
            const.TREE_TAG_MODULETYPE_PAR_LIST,
            [x for x in items if isinstance(x, ParameterMapping)],
        )

    def invocation_tail(self, items: list[TransformerItem]) -> TransformerTree | None:
        """Grammar invocation_tail -> optional parameter list Tree."""
        for it in items:
            if is_tree(it) and it.data == const.TREE_TAG_MODULETYPE_PAR_LIST:
                return it
        return None

    def scan_group(self, items: list[TransformerItem]) -> GroupConnInfo:
        """Grammar scan_group -> group connection info with VarRef and global flag."""
        is_global = any(it is GLOBAL_KEYWORD for it in items)
        var: VarRef | None = None
        for it in items:
            if isinstance(it, VarRef):
                var = it
        return GroupConnInfo(var, is_global)

    @v_args(meta=True)
    def variable_item(self, meta: Meta, items: list[TransformerItem]) -> tuple[str, str | None, SourceSpan | None]:
        """Grammar variable_item -> (name, description, span) tuple."""
        if not items or not isinstance(items[0], str):
            raise ValueError("variable_item missing variable name")
        name = items[0]
        desc = None
        if len(items) > 1 and isinstance(items[1], str):
            desc = items[1]
        return (name, desc, meta_span(meta))

    def duration_value(self, items: list[TransformerItem]) -> tuple[TransformerItem, bool]:
        """Grammar duration_value -> (quoted content, is_duration=True) tuple."""
        value = items[1] if len(items) > 1 else None
        return (value, True)

    def opt_var_init(self, items: list[TransformerItem]) -> tuple[TransformerItem, bool] | None:
        """Grammar opt_var_init -> (value, is_duration) tuple or None."""
        if not items:
            return None
        init_value = items[1] if len(items) > 1 else None
        if is_object_tuple(init_value) and len(init_value) == 2 and isinstance(init_value[1], bool):
            return (init_value[0], init_value[1])
        return (init_value, False)

    def time_value(self, items: list[TransformerItem]) -> dict[str, str | None]:
        """Grammar time_value -> dict with the quoted time content.

        The ``Time_Value`` keyword is a ``Token`` and subclasses ``str``, so it
        must be skipped explicitly: otherwise the keyword itself becomes the
        payload text and the formatter writes ``Time_Value "Time_Value"``.
        Parsed input always carries the quoted string; the ``None`` fallback is
        only for direct legacy transformer calls.
        """
        time_string = None
        for it in items:
            if isinstance(it, Token):
                continue
            if isinstance(it, str):
                time_string = it
        return {const.GRAMMAR_VALUE_TIME_VALUE: time_string}

    def variable_group(self, items: list[TransformerItem]) -> list[Variable]:
        """Grammar variable_group -> list of Variables with common datatype and modifiers."""
        items = [x for x in items if x is not None]

        var_items: list[tuple[str, str | None, SourceSpan | None]] = []
        idx = 0
        while idx < len(items):
            current = items[idx]
            if not is_object_tuple(current) or len(current) != 3:
                break
            name_raw, desc_raw, span_raw = current
            if not (
                isinstance(name_raw, str)
                and (desc_raw is None or isinstance(desc_raw, str))
                and (span_raw is None or isinstance(span_raw, SourceSpan))
            ):
                break
            var_items.append((name_raw, desc_raw, span_raw))
            idx += 1
        if not var_items:
            return []

        global_flag = False
        if idx < len(items) and isinstance(items[idx], GlobalKeyword):
            global_flag = True
            idx += 1

        if idx >= len(items):
            raise ValueError("Expected datatype NAME in variable_group")
        datatype_raw = items[idx]
        if not isinstance(datatype_raw, str):
            raise ValueError("Expected datatype NAME in variable_group")
        datatype = datatype_raw
        idx += 1

        modifier_flags, attribute_order, idx = _scan_variable_modifiers(items, idx)

        init_value: object | None = None
        init_is_duration = False
        if idx < len(items):
            init_raw = items[idx]
            if is_object_tuple(init_raw):
                if len(init_raw) == 2:
                    init_value = init_raw[0]
                    init_is_duration = isinstance(init_raw[1], bool) and init_raw[1]
                else:
                    init_value = init_raw
            else:
                init_value = init_raw

        resolved_init_value: InitValue | None = None if init_value is DEFAULT_INIT else cast(InitValue, init_value)
        has_explicit_default: bool = init_value is DEFAULT_INIT

        variables: list[Variable] = []
        for name, desc, declaration_span in var_items:
            # A group shares one written init payload. Rebuild a mutable payload
            # per variable so mutating one variable's value cannot change its
            # siblings.
            variable_init = (
                deepcopy(resolved_init_value) if isinstance(resolved_init_value, dict) else resolved_init_value
            )
            variables.append(
                Variable(
                    name=name,
                    datatype=datatype,
                    global_var=global_flag,
                    const=modifier_flags["const"],
                    state=modifier_flags["state"],
                    opsave=modifier_flags["opsave"],
                    secure=modifier_flags["secure"],
                    init_value=variable_init,
                    has_explicit_default=has_explicit_default,
                    description=desc,
                    declaration_span=declaration_span,
                    # A bare ``Duration_Value`` has no payload text, so the
                    # marker must survive on its own. Dropping it when the value
                    # is absent silently rewrote ``:= Duration_Value`` as no
                    # initializer at all.
                    init_is_duration=init_is_duration,
                    attribute_order=tuple(attribute_order),
                )
            )
        return variables

    def variable_list(self, items: list[TransformerItem]) -> TransformerTree:
        """Grammar variable_list -> Tree of all Variables in group."""
        out: list[TransformerItem] = []
        for group in items:
            if is_item_list(group):
                out.extend(group)
        return Tree[object](const.TREE_TAG_VAR_LIST, out)

    def moduleparameters(self, items: list[TransformerItem]) -> TransformerTree:
        """Grammar moduleparameters -> Tree of module parameter Variables."""
        parameters: list[TransformerItem] = []
        for it in items:
            if is_tree(it) and it.data == const.TREE_TAG_VAR_LIST:
                parameters = tree_children(it)
        return Tree[object](const.GRAMMAR_VALUE_MODULEPARAMETERS, parameters)

    def localvariables(self, items: list[TransformerItem]) -> TransformerTree:
        """Grammar localvariables -> Tree of local Variables."""
        variables: list[TransformerItem] = []
        for it in items:
            if is_tree(it) and it.data == const.TREE_TAG_VAR_LIST:
                variables = tree_children(it)
        return Tree[object](const.GRAMMAR_VALUE_LOCALVARIABLES, variables)

    def submodules(self, items: list[TransformerItem]) -> TransformerTree:
        """Grammar submodules -> Tree of module invocation nodes."""
        submodule_items: list[TransformerItem] = []
        for item in flatten_items(items):
            if isinstance(item, (SingleModule, FrameModule, ModuleTypeInstance)):
                submodule_items.append(item)
        return Tree[object](const.TREE_TAG_SUBMODULES, submodule_items)

    @v_args(meta=True)
    def record(self, meta: Meta, items: list[TransformerItem]) -> DataType:
        """Grammar record -> DataType definition with optional description and fields."""
        name: str | None = None
        description: str | None = None
        datecode: int | None = None
        fields: list[Variable] = []
        trailing_comments: list[CodeComment] = []

        for item in items:
            if isinstance(item, CodeComment):
                trailing_comments.append(item)
            elif isinstance(item, Token):
                # Grammar keywords such as RECORD_KW subclass ``str``; they are
                # spelling, never the record's description.
                continue
            elif isinstance(item, str):
                if name is None:
                    name = item
                elif description is None:
                    description = item
            elif isinstance(item, int) and not isinstance(item, bool) and datecode is None:
                datecode = item
            elif is_tree(item) and item.data == const.TREE_TAG_VAR_LIST:
                fields = [child for child in tree_children(item) if isinstance(child, Variable)]

        if name is None:
            raise ValueError("record is missing datatype name")

        return DataType(
            name=name,
            description=description,
            datecode=datecode,
            var_list=fields,
            declaration_span=meta_span(meta),
            trailing_comments=trailing_comments,
        )

    def datatype_typedefinitions(self, items: list[TransformerItem]) -> TransformerTree:
        """Grammar datatype_typedefinitions -> Tree of DataType records."""
        records: list[TransformerItem] = []
        for item in items:
            if isinstance(item, DataType):
                records.append(item)
            elif is_tree(item):
                records.extend([child for child in tree_children(item) if isinstance(child, DataType)])
        return Tree[object](const.TREE_TAG_DATATYPE_LIST, records)


__all__ = ["ModuleAssemblyMixin"]
