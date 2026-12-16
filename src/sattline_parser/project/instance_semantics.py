"""Instance-aware call facts for module-type expansions.

The ordinary index records calls where they are written in a module-type
definition. This view specializes those call AST nodes once per concrete
module-type invocation, applying the invocation's parameter mappings so
arguments get their actual datatype, storage identity, literal value, and
reference target. Journal and event semantic facts then run over the
specialized sites instead of treating an unbound ``AnyType`` formal as a call
argument.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from sattline_parser.builtins.functions import BuiltinFunction, get_function_signature
from sattline_parser.models.ast_model import FloatLiteral, IntLiteral, ScalarDatatype, SourceSpan
from sattline_parser.models.expressions import (
    BinOp,
    BoolOp,
    Compare,
    FuncCall,
    NotOp,
    TernaryOp,
    UnaryOp,
    VarRef,
)
from sattline_parser.models.identifiers import IdentifierSegment, parse_identifier_segments
from sattline_parser.validation.mapping_storage import FieldPath, StorageIdentity, resolve_variable_storage
from sattline_parser.validation.type_graph import OwnerKey
from sattline_parser.validation.typing import (
    format_datatype,
    merge_compatible_types,
    merge_numeric_types,
    normalize_builtin_datatype,
)

from .introspection import (
    ArgumentKind,
    CallArgumentFact,
    CallKind,
    ReferenceOrigin,
    ResolvedCall,
    ResolvedDefinition,
    UnresolvedReason,
)
from .models import SattLineProgram
from .semantic_facts import SemanticCallSite
from .storage import ExpandedCallOccurrence, StorageExpansion

__all__ = ["build_instance_call_sites"]

type _DefinitionForLocation = Callable[[str, tuple[str, ...], str], str | None]
type _DefinitionForNode = Mapping[int, str]
type _DefinitionLookup = Callable[[str], ResolvedDefinition | None]

_EXPRESSION_WITH_SPAN = (
    VarRef,
    BoolOp,
    NotOp,
    Compare,
    BinOp,
    UnaryOp,
    FuncCall,
    TernaryOp,
)


def _file_name(program: SattLineProgram) -> str:
    if program.source_path is not None:
        return program.source_path.name
    if program.code.origin_file:
        return program.code.origin_file
    return program.name


def _library_name(program: SattLineProgram) -> str | None:
    return program.library if program.library is not None else program.code.origin_lib


def _source_key(file: str, library: str | None) -> str:
    return f"{library}/{file}" if library else file


def _literal_span(value: object) -> SourceSpan | None:
    if isinstance(value, (IntLiteral, FloatLiteral)):
        return value.span
    return None


def _expression_span(value: object) -> SourceSpan | None:
    if isinstance(value, _EXPRESSION_WITH_SPAN):
        return value.span
    return None


def _argument_segments(argument: VarRef) -> tuple[IdentifierSegment, ...]:
    segments = tuple(segment for segment in argument.segments if segment.spelling)
    if segments:
        return segments
    return tuple(segment for segment in parse_identifier_segments(argument.name) if segment.spelling)


class _InstanceCallResolver:
    def __init__(
        self,
        *,
        definition_key_for_location: _DefinitionForLocation,
        definition_key_for_node: _DefinitionForNode,
        definition_lookup: _DefinitionLookup,
    ) -> None:
        self._definition_key_for_location = definition_key_for_location
        self._definition_key_for_node = definition_key_for_node
        self._definition_lookup = definition_lookup

    def resolve(self, occurrence: ExpandedCallOccurrence) -> SemanticCallSite:
        call = occurrence.call
        signature = get_function_signature(call.name)
        if signature is None:
            call_kind = CallKind.UNKNOWN
            target: str | None = None
            unresolved: UnresolvedReason | None = UnresolvedReason.UNKNOWN_RULE
        else:
            call_kind = CallKind.FUNCTION if signature.kind == "function" else CallKind.PROCEDURE
            target = signature.name
            unresolved = None
        arguments = tuple(
            self._argument_fact(occurrence, argument, position, signature)
            for position, argument in enumerate(call.args, start=1)
        )
        ast_program = occurrence.ast_unit.program
        runtime_program = occurrence.runtime_unit.program
        file = _file_name(ast_program)
        library = _library_name(ast_program)
        source = _source_key(file, library)
        span = call.span
        line = span.line if span is not None else 0
        column = span.column if span is not None else 0
        length = (span.end - span.start) if span is not None else 0
        resolved_call = ResolvedCall(
            owner=occurrence.runtime_unit.unit_key,
            program=runtime_program.name,
            source=source,
            file=file,
            library=library,
            name=call.name,
            target=target,
            signature=signature,
            call_kind=call_kind,
            line=line,
            column=column,
            length=length,
            module_path=occurrence.module_path,
            span=span,
            argument_facts=arguments,
            unresolved_reason=unresolved,
            origin=ReferenceOrigin.SOURCE,
            instance_path=occurrence.instance_path,
        )
        return SemanticCallSite(
            call=resolved_call,
            arguments=tuple(call.args),
            scope=occurrence.scope,
            type_graph=occurrence.type_graph,
            program_code=occurrence.runtime_unit.program.code,
        )

    def _argument_fact(
        self,
        occurrence: ExpandedCallOccurrence,
        argument: object,
        position: int,
        signature: BuiltinFunction | None,
    ) -> CallArgumentFact:
        direction = (
            signature.parameters[position - 1].direction
            if signature is not None and position <= len(signature.parameters)
            else None
        )
        if isinstance(argument, VarRef):
            storage = resolve_variable_storage(argument, occurrence.scope, None, occurrence.type_graph)
            if storage.datatype is not None:
                datatype = format_datatype(storage.datatype)
            else:
                inferred = self._instance_expression_datatype(occurrence, argument)
                datatype = None if inferred is None else format_datatype(inferred)
            return CallArgumentFact(
                position=position,
                kind=ArgumentKind.VARIABLE,
                datatype=datatype,
                direction=direction,
                literal=storage.literal_value,
                reference_key=self._reference_key(occurrence, argument, storage.identity, storage.field_offset),
                text=argument.name,
                span=argument.span,
            )
        if isinstance(argument, (bool, int, float, str)):
            return CallArgumentFact(
                position=position,
                kind=ArgumentKind.LITERAL,
                datatype=self._expression_datatype(occurrence, argument),
                direction=direction,
                literal=argument,
                reference_key=None,
                text=str(argument),
                span=_literal_span(argument),
            )
        return CallArgumentFact(
            position=position,
            kind=ArgumentKind.EXPRESSION,
            datatype=self._expression_datatype(occurrence, argument),
            direction=direction,
            literal=None,
            reference_key=None,
            text=None,
            span=_expression_span(argument),
        )

    def _expression_datatype(self, occurrence: ExpandedCallOccurrence, expression: object) -> str | None:
        inferred = self._instance_expression_datatype(occurrence, expression)
        return None if inferred is None else format_datatype(inferred)

    def _instance_expression_datatype(
        self,
        occurrence: ExpandedCallOccurrence,
        expression: object,
    ) -> ScalarDatatype | str | None:
        if isinstance(expression, bool):
            return ScalarDatatype.BOOLEAN
        if isinstance(expression, (IntLiteral, int)) and not isinstance(expression, bool):
            return ScalarDatatype.INTEGER
        if isinstance(expression, (FloatLiteral, float)):
            return ScalarDatatype.REAL
        if isinstance(expression, str):
            return ScalarDatatype.STRING
        if isinstance(expression, VarRef):
            storage = resolve_variable_storage(expression, occurrence.scope, None, occurrence.type_graph)
            return storage.datatype
        if isinstance(expression, (Compare, BoolOp, NotOp)):
            return ScalarDatatype.BOOLEAN
        if isinstance(expression, BinOp):
            return merge_numeric_types(
                [
                    self._instance_expression_datatype(occurrence, expression.left),
                    self._instance_expression_datatype(occurrence, expression.right),
                ]
            )
        if isinstance(expression, UnaryOp):
            return merge_numeric_types([self._instance_expression_datatype(occurrence, expression.operand)])
        if isinstance(expression, TernaryOp):
            branch_types = [
                self._instance_expression_datatype(occurrence, value) for _condition, value in expression.branches
            ]
            if expression.else_expr is not None:
                branch_types.append(self._instance_expression_datatype(occurrence, expression.else_expr))
            return merge_compatible_types(branch_types)
        if isinstance(expression, FuncCall):
            signature = get_function_signature(expression.name)
            if signature is None:
                return None
            if signature.return_rules:
                argument_types = [self._instance_expression_datatype(occurrence, arg) for arg in expression.args]
                resolved = signature.resolve_return_type(argument_types)
                return None if resolved is None else normalize_builtin_datatype(resolved)
            if signature.return_type is None:
                return None
            return normalize_builtin_datatype(signature.return_type)
        return None

    @staticmethod
    def _definition_owner(
        occurrence: ExpandedCallOccurrence,
        owner: str,
    ) -> OwnerKey | None:
        graph = occurrence.type_graph
        if occurrence.ast_unit.mapping_key == occurrence.runtime_unit.mapping_key:
            return None
        if owner == occurrence.ast_unit.unit_key:
            return graph.owner_key_for_unit(occurrence.ast_unit.mapping_key)
        if owner == occurrence.runtime_unit.unit_key:
            return graph.owner_key_for_unit(occurrence.runtime_unit.mapping_key)
        return None

    def _field_chain_key(
        self,
        occurrence: ExpandedCallOccurrence,
        root_variable_datatype: ScalarDatatype | str,
        fields: tuple[str, ...],
        owner: OwnerKey | None,
    ) -> str | None:
        if not fields:
            return None
        chain = occurrence.type_graph.resolve_field_path(root_variable_datatype, fields, owner=owner)
        if chain is None:
            if owner is not None:
                chain = occurrence.type_graph.resolve_field_path(root_variable_datatype, fields)
            if chain is None:
                return None
        field_variable = chain[-1].variable
        if field_variable is None:
            return None
        return self._definition_key_for_node.get(id(field_variable))

    def _reference_key(
        self,
        occurrence: ExpandedCallOccurrence,
        argument: VarRef,
        identity: StorageIdentity | None,
        field_offset: FieldPath,
    ) -> str | None:
        segments = _argument_segments(argument)
        fields = tuple(segment.spelling for segment in segments[1:])
        if identity is not None:
            root_name = identity.folded_segments[0] if identity.folded_segments else ""
            root_key = self._definition_key_for_location(
                identity.owner,
                identity.module_path,
                root_name,
            )
            if root_key is not None:
                if not identity.field_offset.folded_segments:
                    return root_key
                root_definition = self._definition_lookup(root_key)
                if root_definition is not None and root_definition.datatype is not None:
                    owner = self._definition_owner(occurrence, root_definition.owner)
                    field_key = self._field_chain_key(
                        occurrence,
                        root_definition.datatype,
                        identity.field_offset.folded_segments,
                        owner,
                    )
                    if field_key is not None:
                        return field_key
        segment = segments[0] if segments else None
        reference = occurrence.scope.lookup_declaration(segment if segment is not None else argument.name)
        if reference is None:
            return None
        root_key = self._definition_key_for_node.get(id(reference[1]))
        if not fields:
            return root_key
        _, root_variable = reference
        owner = None
        if occurrence.ast_unit.mapping_key != occurrence.runtime_unit.mapping_key:
            owner = occurrence.type_graph.owner_key_for_unit(occurrence.ast_unit.mapping_key)
        field_key = self._field_chain_key(occurrence, root_variable.datatype, fields, owner)
        return field_key if field_key is not None else root_key


def build_instance_call_sites(
    expansion: StorageExpansion,
    *,
    definition_key_for_location: _DefinitionForLocation,
    definition_key_for_node: _DefinitionForNode,
    definition_lookup: _DefinitionLookup,
) -> tuple[SemanticCallSite, ...]:
    """Specialize every expanded module-type call occurrence into a call fact."""
    resolver = _InstanceCallResolver(
        definition_key_for_location=definition_key_for_location,
        definition_key_for_node=definition_key_for_node,
        definition_lookup=definition_lookup,
    )
    calls: list[SemanticCallSite] = []
    for occurrence in expansion.calls:
        calls.append(resolver.resolve(occurrence))
    return tuple(calls)
