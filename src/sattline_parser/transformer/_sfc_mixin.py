"""SFC (Sequence Function Chart) mixin for SLTransformer.

Handles sequence elements, transitions, steps, equation blocks, and related SFC constructs.
"""

from __future__ import annotations

from typing import Literal

from lark import Token, Tree
from lark.tree import Meta

from sattline_parser.grammar import constants as const
from sattline_parser.models.ast_model import (
    CodeComment,
    CodeItem,
    Equation,
    ModuleCode,
    Sequence,
    SFCAlternative,
    SFCBodyItem,
    SFCCodeBlocks,
    SFCFork,
    SFCParallel,
    SFCStep,
    SFCSubsequence,
    SFCTransition,
    SFCTransitionSub,
)
from sattline_parser.models.expressions import (
    Assignment,
    BinOp,
    BoolOp,
    Compare,
    FuncCall,
    FuncCallStmt,
    IfStmt,
    NotOp,
    SLExpression,
    TernaryOp,
    UnaryOp,
    VarRef,
)

from ._comments_mixin import is_comment_tree
from ._module_shared import (
    CodeBlockPayload,
    LayoutPayload,
    QuotedDescription,
    TransformerItem,
    TransformerTree,
    TransformSharingMixin,
    coord_pair,
    is_item_list,
    is_tree,
    tree_children,
    v_args,
)

SfcBody = list[SFCBodyItem]

_SEQUENCE_OPTION_SPELLINGS = frozenset(
    {
        const.GRAMMAR_VALUE_SEQCONTROL.casefold(),
        const.GRAMMAR_VALUE_SEQTIMER.casefold(),
    }
)


def _seq_control_options(tree: TransformerTree) -> tuple[str, ...]:
    """Read the sequence option spellings in source order, repetitions kept."""
    options: list[str] = []
    stack: list[object] = list(reversed(tree_children(tree)))
    while stack:
        child = stack.pop()
        if isinstance(child, (Token, str)):
            spelling = str(child)
        elif is_tree(child):
            stack.extend(reversed(tree_children(child)))
            continue
        else:
            continue
        if spelling.casefold() in _SEQUENCE_OPTION_SPELLINGS:
            options.append(spelling)
    return tuple(options)


def _seq_control_flags(tree: TransformerTree) -> tuple[bool, bool]:
    """Read the optional ``SeqControl``/``SeqTimer`` markers of a sequence."""
    folded = {option.casefold() for option in _seq_control_options(tree)}
    return "seqcontrol" in folded, "seqtimer" in folded


def _tree_layout(tree: TransformerTree) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """Read an untransformed ``layout`` Tree's two coordinate pairs, when present."""
    coords: list[tuple[float, float]] = []
    for child in tree_children(tree):
        child_coord = coord_pair(child)
        if child_coord is not None:
            coords.append(child_coord)
    if len(coords) != 2:
        return None
    return coords[0], coords[1]


def _apply_layout(
    position: tuple[float, float] | None,
    size: tuple[float, float] | None,
    item: TransformerItem,
) -> tuple[tuple[float, float] | None, tuple[float, float] | None] | None:
    """Apply a layout payload or coordinate pair, returning ``None`` when none."""
    if isinstance(item, LayoutPayload):
        return item.position, item.size
    coord = coord_pair(item)
    if coord is not None:
        if position is None:
            return coord, size
        if size is None:
            return position, coord
        return position, size
    if is_tree(item) and item.data == "layout":
        parsed = _tree_layout(item)
        if parsed is not None:
            return parsed
        return position, size
    return None


def _sequence_code(tree: TransformerTree, rule: str = "sequence") -> list[SFCBodyItem]:
    """Read one ``sequence_body`` tree into SFC body items."""
    code: list[SFCBodyItem] = []
    for child in tree_children(tree):
        if isinstance(child, Token):
            continue
        if isinstance(
            child,
            (
                SFCStep,
                SFCTransition,
                SFCTransitionSub,
                SFCAlternative,
                SFCParallel,
                SFCSubsequence,
                CodeComment,
            ),
        ):
            code.append(child)
        else:
            raise ValueError(f"{rule} unexpected code item: {type(child).__name__}: {child!r}")
    return code


class SFCMixin(TransformSharingMixin):
    """Mixin providing SFC (sequence function chart) transformation methods."""

    def _flatten_code_body(self, items: list[TransformerItem]) -> list[CodeItem]:
        """Flatten code-comment runs into a flat code list with CodeComment inline."""
        flat: list[CodeItem] = []
        for item in items:
            if is_item_list(item):
                for child in item:
                    if isinstance(child, (Assignment, FuncCallStmt, IfStmt, CodeComment)):
                        flat.append(child)
                    else:
                        raise ValueError(f"code body unexpected item: {type(child).__name__}: {child!r}")
            elif isinstance(item, Token):
                continue
            elif isinstance(item, (Assignment, FuncCallStmt, IfStmt, CodeComment)):
                flat.append(item)
            else:
                raise ValueError(f"code body unexpected item: {type(item).__name__}: {item!r}")
        return flat

    def entercode(self, items: list[TransformerItem]) -> CodeBlockPayload:
        """Grammar entercode -> normalized enter block payload."""
        return CodeBlockPayload(kind="enter", items=tuple(self._flatten_code_body(items)))

    def activecode(self, items: list[TransformerItem]) -> CodeBlockPayload:
        """Grammar activecode -> normalized active block payload."""
        return CodeBlockPayload(kind="active", items=tuple(self._flatten_code_body(items)))

    def exitcode(self, items: list[TransformerItem]) -> CodeBlockPayload:
        """Grammar exitcode -> normalized exit block payload."""
        return CodeBlockPayload(kind="exit", items=tuple(self._flatten_code_body(items)))

    def code_blocks(self, items: list[TransformerItem]) -> SFCCodeBlocks:
        """Grammar code_blocks -> SFCCodeBlocks with enter/active/exit blocks."""
        statements: dict[str, list[CodeItem]] = {"enter": [], "active": [], "exit": []}
        for item in items:
            if not isinstance(item, CodeBlockPayload):
                raise ValueError(f"code_blocks expected CodeBlockPayload items; got: {type(item).__name__}: {item!r}")
            statements[item.kind].extend(item.items)
        return SFCCodeBlocks(
            enter=statements["enter"],
            active=statements["active"],
            exit=statements["exit"],
        )

    def modulecode(self, items: list[TransformerItem]) -> ModuleCode:
        """Grammar modulecode -> ModuleCode with written sequences and equations in order."""
        ordered: list[Sequence | Equation] = []
        sequences: list[Sequence] = []
        equation_blocks: list[Equation] = []

        for item in items:
            if isinstance(item, Token):
                continue
            if isinstance(item, Sequence):
                ordered.append(item)
                sequences.append(item)
            elif isinstance(item, Equation):
                ordered.append(item)
                equation_blocks.append(item)
            else:
                raise ValueError(f"modulecode expected Sequence/Equation; got: {type(item).__name__}: {item!r}")

        return ModuleCode(
            items=ordered or None,
            sequences=sequences or None,
            equationblocks=equation_blocks or None,
        )

    def seqinitstep(self, items: list[TransformerItem]) -> SFCStep:
        """Grammar seqinitstep -> SEQINITSTEP NAME? code_blocks seqfork?."""
        return self._step(items, "init", "seqinitstep")

    def _step(self, items: list[TransformerItem], kind: str, rule: str) -> SFCStep:
        """Shared SEQINITSTEP / SEQSTEP shape: name, code blocks, optional fork."""
        name: str | None = None
        code: SFCCodeBlocks | None = None
        fork: SFCFork | None = None
        for item in items:
            if isinstance(item, Token):
                if item.type == const.TOKEN_NAME and name is None:
                    name = str(item)
                continue
            if isinstance(item, SFCFork):
                fork = item
            elif isinstance(item, SFCCodeBlocks):
                code = item
            elif isinstance(item, str) and name is None:
                name = item
            else:
                raise ValueError(f"{rule} unexpected item shape")
        if code is None:
            raise ValueError(f"{rule} expected code_blocks")
        return SFCStep(kind=kind, name=name, code=code, fork=fork)

    def seqstep(self, items: list[TransformerItem]) -> SFCStep:
        """Grammar seqstep -> SEQSTEP NAME? code_blocks seqfork?."""
        return self._step(items, "step", "seqstep")

    def seqtransition(self, items: list[TransformerItem]) -> SFCTransition:
        """Grammar seqtransition -> SEQTRANSITION NAME? (WAIT_FOR expression)? seqfork?.

        Both the name and the guard are optional; an absent guard is kept as
        ``None`` because the compiler lowers it to true and a round-trip must
        not invent a ``WAIT_FOR True``.
        """
        items = [item for item in items if not is_comment_tree(item)]
        name: str | None = None
        condition: SLExpression | None = None
        fork: SFCFork | None = None
        wait_seen = False
        for item in items:
            if isinstance(item, Token):
                if item.type == const.GRAMMAR_VALUE_WAIT_FOR:
                    wait_seen = True
                elif item.type == const.TOKEN_NAME and name is None and not wait_seen:
                    name = str(item)
                continue
            if isinstance(item, SFCFork):
                fork = item
                continue
            if wait_seen and condition is None:
                if not isinstance(
                    item, (VarRef, BoolOp, NotOp, Compare, BinOp, UnaryOp, FuncCall, TernaryOp, bool, int, float, str)
                ):
                    raise ValueError(f"seqtransition expected an expression; got: {type(item).__name__}: {item!r}")
                condition = item
                continue
            if isinstance(item, str) and name is None and not wait_seen:
                name = item
                continue
            raise ValueError(f"seqtransition unexpected item: {type(item).__name__}: {item!r}")
        if wait_seen and condition is None:
            raise ValueError(f"seqtransition expected an expression after WAIT_FOR; got: {items!r}")
        return SFCTransition(name=name, condition=condition, fork=fork)

    def seqtransitionsub(self, items: list[TransformerItem]) -> SFCTransitionSub:
        """Grammar seqtransitionsub -> SUBSEQTRANSITION NAME? sequence_body ENDSUBSEQTRANSITION."""
        if len(items) == 3:
            name: str | None = None
            candidate = items[1]
            if not is_tree(candidate) or candidate.data != const.KEY_SEQUENCE_BODY:
                raise ValueError(
                    f"seqtransitionsub expected (SUBSEQTRANSITION, sequence_body, ENDSUBSEQTRANSITION); got: {items!r}"
                )
            tree = candidate
        elif len(items) == 4 and isinstance(items[1], str):
            name = items[1]
            candidate = items[2]
            if not is_tree(candidate) or candidate.data != const.KEY_SEQUENCE_BODY:
                raise ValueError(
                    f"seqtransitionsub expected (SUBSEQTRANSITION, NAME, sequence_body, ENDSUBSEQTRANSITION); got: {items!r}"
                )
            tree = candidate
        else:
            raise ValueError(
                f"seqtransitionsub expected (SUBSEQTRANSITION, [NAME], sequence_body, ENDSUBSEQTRANSITION); got: {items!r}"
            )
        return SFCTransitionSub(name=name, body=_sequence_code(tree, "seqtransitionsub"))

    def _subsequence_body(self, items: list[TransformerItem], rule: str) -> tuple[str | None, SfcBody]:
        """Shared SUBSEQUENCE / SUBSEQSTEP shape: optional name plus a body."""
        name: str | None = None
        body: SfcBody | None = None
        for item in items:
            if isinstance(item, Token):
                if item.type == const.TOKEN_NAME and name is None:
                    name = str(item)
                continue
            if isinstance(item, str) and name is None:
                name = item
                continue
            if is_tree(item) and item.data == const.KEY_SEQUENCE_BODY:
                body = _sequence_code(item, rule)
                continue
            raise ValueError(f"{rule} unexpected item in the sub-sequence shape")
        if body is None:
            raise ValueError(f"{rule} expected a sequence_body; got: {items!r}")
        return name, body

    def seqsub(self, items: list[TransformerItem]) -> SFCSubsequence:
        """Grammar seqsub -> SUBSEQUENCE NAME? sequence_body ENDSUBSEQUENCE."""
        name, body = self._subsequence_body(items, "seqsub")
        return SFCSubsequence(name=name, body=body, kind="sequence")

    def seqsubstep(self, items: list[TransformerItem]) -> SFCSubsequence:
        """Grammar seqsubstep -> SUBSEQSTEP NAME? sequence_body ENDSUBSEQSTEP."""
        name, body = self._subsequence_body(items, "seqsubstep")
        return SFCSubsequence(name=name, body=body, kind="substep")

    def _collect_sequence_branches(self, items: list[TransformerItem], rule: str) -> list[SfcBody]:
        branches: list[SfcBody] = []
        for item in items:
            if isinstance(item, Token):
                continue
            if not is_tree(item):
                raise ValueError(f"{rule} expected sequence_body Trees; got: {type(item).__name__}: {item!r}")
            if item.data != const.KEY_SEQUENCE_BODY:
                raise ValueError(f"{rule} expected sequence_body Trees; got Tree({item.data!r})")
            branches.append(_sequence_code(item, rule))
        if not branches:
            raise ValueError(f"{rule} expected at least two sequence_body branches; got: {items!r}")
        return branches

    def seqalternative(self, items: list[TransformerItem]) -> SFCAlternative:
        """Grammar seqalternative -> ALTERNATIVESEQ sequence_body (ALTERNATIVEBRANCH sequence_body)+ ENDALTERNATIVE."""
        branches = self._collect_sequence_branches(items, "seqalternative")
        return SFCAlternative(branches=branches)

    def seqparallel(self, items: list[TransformerItem]) -> SFCParallel:
        """Grammar seqparallel -> PARALLELSEQ sequence_body (PARALLELBRANCH sequence_body)+ ENDPARALLEL."""
        branches = self._collect_sequence_branches(items, "seqparallel")
        return SFCParallel(branches=branches)

    def seqfork(self, items: list[TransformerItem]) -> SFCFork:
        """Grammar seqfork -> SEQFORK NAME ("," NAME)* SEQBREAK?."""
        targets: list[str] = []
        has_break = False
        for item in items:
            if isinstance(item, Token):
                if item.type == const.GRAMMAR_VALUE_SEQBREAK:
                    has_break = True
                elif item.type == const.TOKEN_NAME:
                    targets.append(str(item))
                continue
            if type(item) is str:
                targets.append(item)
        targets_tuple = tuple(targets)
        if not targets_tuple:
            raise ValueError(f"seqfork expected at least one NAME target; got: {items!r}")
        return SFCFork(targets=targets_tuple, has_break=has_break)

    @v_args(meta=True)
    def seq_element(self, meta: Meta, items: list[TransformerItem]) -> SFCBodyItem:
        """Grammar seq_element -> the element node, carrying its source span.

        One hook for every position-bearing element (steps, transitions,
        alternatives, parallels, subsequences and loops), so the sequence-position
        diagnostics can report a location instead of a bare message.
        """
        node = next((item for item in items if not isinstance(item, Token)), None)
        if node is None:
            raise ValueError(f"seq_element expected an element; got: {items!r}")
        if not isinstance(
            node,
            (SFCStep, SFCTransition, SFCTransitionSub, SFCAlternative, SFCParallel, SFCSubsequence),
        ):
            raise ValueError(f"seq_element expected an element; got: {type(node).__name__}: {node!r}")
        span = self._shared_meta_span(meta)
        if span is not None:
            node.span = span
        return node

    def sequence_body(self, items: list[TransformerItem]) -> TransformerTree:
        """Grammar sequence_body -> Tree of SFC sequence elements with CodeComments inline."""
        flat: list[TransformerItem] = []
        for item in items:
            if is_item_list(item):
                flat.extend(item)
            else:
                flat.append(item)
        return Tree[object](const.KEY_SEQUENCE_BODY, flat)

    def quoted_description(self, items: list[TransformerItem]) -> QuotedDescription:
        """Grammar quoted_description -> the unquoted description payload."""
        for item in items:
            if isinstance(item, Token):
                continue
            if isinstance(item, str):
                return QuotedDescription(item)
        raise ValueError(f"quoted_description expected a STRING; got: {items!r}")

    def layout(self, items: list[TransformerItem]) -> LayoutPayload:
        """Grammar layout -> the required coordinate/size pair."""
        position: tuple[float, float] | None = None
        size: tuple[float, float] | None = None
        for item in items:
            coord = coord_pair(item)
            if coord is None:
                continue
            if position is None:
                position = coord
            elif size is None:
                size = coord
        if position is None or size is None:
            raise ValueError("layout expected codeblock_coord and objsizedef")
        return LayoutPayload(position=position, size=size)

    @v_args(meta=True)
    def sequence(self, meta: Meta, items: list[TransformerItem]) -> Sequence:
        """Grammar sequence -> Sequence with optional description, layout and options."""
        name: str | None = None
        description: str | None = None
        position: tuple[float, float] | None = None
        size: tuple[float, float] | None = None
        seq_options: list[str] = []
        seqcontrol = False
        seqtimer = False
        code: list[SFCBodyItem] = []
        layer_info: int | None = None
        seqtype = const.GRAMMAR_VALUE_SEQUENCE

        for item in items:
            if isinstance(item, Token):
                if item.type == const.GRAMMAR_VALUE_SEQUENCE:
                    seqtype = const.GRAMMAR_VALUE_SEQUENCE
                elif item.type == const.GRAMMAR_VALUE_OPENSEQUENCE:
                    seqtype = const.GRAMMAR_VALUE_OPENSEQUENCE
                continue

            if isinstance(item, QuotedDescription):
                description = item.text
                continue

            if isinstance(item, int) and not isinstance(item, bool):
                if layer_info is None:
                    layer_info = item
                continue

            if isinstance(item, str) and name is None:
                name = item
                continue

            layout = _apply_layout(position, size, item)
            if layout is not None:
                position, size = layout
                continue

            if is_tree(item) and item.data == const.KEY_SEQ_CONTROL_OPS:
                seq_options.extend(_seq_control_options(item))
                control, timer = _seq_control_flags(item)
                seqcontrol = seqcontrol or control
                seqtimer = seqtimer or timer
                continue

            if is_tree(item) and item.data == const.KEY_SEQUENCE_BODY:
                code = _sequence_code(item)

        options_tuple = tuple(seq_options)
        return Sequence(
            name=name,
            type=seqtype,
            description=description,
            position=position,
            size=size,
            seq_options=options_tuple,
            seqcontrol=seqcontrol,
            seqtimer=seqtimer,
            code=code,
            layer_info=layer_info,
            declaration_span=self._shared_meta_span(meta),
        )

    @v_args(meta=True)
    def equationblock(self, meta: Meta, items: list[TransformerItem]) -> Equation:
        """Grammar equationblock -> Equation; name/description/layout are optional.

        The form accepts ``EQUATIONBLOCK``/``EQUATIONS`` with no name and no
        coordinate/size metadata, so absence is preserved as ``None``.
        """
        name: str | None = None
        description: str | None = None
        position: tuple[float, float] | None = None
        size: tuple[float, float] | None = None
        code: list[CodeItem] = []
        layer_info: int | None = None
        kind: Literal["equationblock", "equations"] = "equationblock"

        for item in items:
            if isinstance(item, Token):
                if str(item).casefold() == const.GRAMMAR_VALUE_EQUATIONS.casefold():
                    kind = "equations"
                continue

            if isinstance(item, QuotedDescription):
                description = item.text
                continue

            if isinstance(item, int) and not isinstance(item, bool):
                if layer_info is None:
                    layer_info = item
                continue

            if isinstance(item, str) and name is None:
                name = item
                continue

            layout = _apply_layout(position, size, item)
            if layout is not None:
                position, size = layout
                continue

            if isinstance(item, (Assignment, FuncCallStmt, IfStmt, CodeComment)):
                code.append(item)
            else:
                raise ValueError(f"equationblock unexpected code item: {type(item).__name__}: {item!r}")

        return Equation(
            kind=kind,
            name=name,
            description=description,
            position=position,
            size=size,
            code=code,
            layer_info=layer_info,
            declaration_span=self._shared_meta_span(meta),
        )


__all__ = ["SFCMixin"]
