"""Parser-owned incremental fragment and layout cache.

This is a peer of :class:`~sattline_parser.project.ast_cache.FileASTCache` under
``<cache_dir>/fragments`` with its own signed-envelope magic, cache identity,
and schema version. It stores two kinds of records: a per-path layout record
for a ``(code_path, mode)`` pair and referenced fragment records for the cached
root shell, section payloads, and top-level declaration AST nodes. The
fragment cache never reads or writes the whole-file ``file_ast`` store, and a
record from another cache namespace or schema version is a miss.

Every record is encoded with the compact typed AST codec in
:mod:`~sattline_parser.project.ast_codec` and wrapped in the same signed,
header-prefixed envelope shape as the AST cache. Layout data is serialized to
plain codec values (never a pickle), and every reference stored in a layout
record is revalidated against the decoded layout, the fragment headers, and the
decoded fragment nodes before state is returned. A missing, corrupt, or
version-mismatched layout or referenced fragment yields ``None``, never a
partial state.

The cache root is opened through :class:`PrivateDirectory` with the same
privacy and revalidation rules as the AST cache. Read-only handles (for worker
processes) never create a directory, create a key, prune, touch, or write an
entry; the parent process performs all writes and maintenance. Cache writes are
best effort: an encoding, key, or filesystem failure returns ``False`` and
never fails a load.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import stat
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard, cast

import regex
from lark import __version__ as lark_version

from sattline_parser.__version__ import __version__
from sattline_parser.grammar.resolved import grammar_fingerprint
from sattline_parser.incremental.scan import (
    DefinitionsKind,
    ScannedDeclaration,
    ScannedLayout,
    ScannedSection,
    SectionKind,
)
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    FrameModule,
    ModuleSection,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
)
from sattline_parser.models.datecode import effective_datecode
from sattline_parser.names import fold_identifier
from sattline_parser.revisions import DeclarationKind

from . import ast_codec as _ast_codec
from ._atomic import TEMP_SUFFIX, PrivateDirectory, temp_file_is_abandoned
from ._code_identity import compute_code_fingerprint, compute_runtime_identity, interpreter_version
from ._store_envelope import (
    HEADER_LENGTH_WIDTH,
    HMAC_KEY_SIZE,
    MAX_HEADER_BYTES,
    SIGNATURE_SIZE,
    StoreEnvelope,
    StoreKeyCache,
)
from .ast_codec import AST_CODEC_VERSION, decode_payload, encode_payload
from .load_stats import LoadStatsTracker
from .source_proof import SourceSnapshot, source_snapshot

if TYPE_CHECKING:
    from sattline_parser.incremental.fragment import DeclarationFragment

__all__ = [
    "FRAGMENT_CACHE_VERSION",
    "FRAGMENT_COORD_VERSION",
    "MAX_FRAGMENT_CACHE_ENTRIES",
    "FragmentASTCache",
    "FragmentCacheState",
    "FragmentIdentity",
    "declaration_identity",
    "fragment_identity",
]

FRAGMENT_CACHE_VERSION = 2
FRAGMENT_COORD_VERSION = 1

_CACHE_MAGIC = b"SATTLINE-PARSER-FRAGMENT-V2\n"
#: Domain separation for the identity digest, distinct from sibling-cache domains.
_IDENTITY_DOMAIN = b"sattline-parser:fragment-cache\x00"
_KEY_DIR_NAME = "fragments"
_ENTRY_SUFFIX = ".pickle"
_IDENTITY_MARKER_NAME = ".parser-identity"

#: Bound the number of entries in the fragment store. Each saved state writes
#: one layout record, one root-shell record, and one record per declaration.
MAX_FRAGMENT_CACHE_ENTRIES = 4096

#: Read once at import so the identity is stable even if the codec module is
#: monkeypatched later; :func:`_codec_version` still notices either module
#: attribute being changed.
_DEFAULT_AST_CODEC_VERSION = AST_CODEC_VERSION

# Store-local names for the shared envelope constants, so existing direct
# callers of this module keep working unchanged.
_SIGNATURE_SIZE = SIGNATURE_SIZE
_HEADER_LENGTH_WIDTH = HEADER_LENGTH_WIDTH
_MAX_HEADER_BYTES = MAX_HEADER_BYTES
_MAX_CAP_CHECK_INTERVAL = 64
_FOREIGN_IDENTITY_MAX_AGE_SECONDS = 3600.0
_HMAC_KEY_NAME = ".pickle-hmac-key"
_HMAC_KEY_SIZE = HMAC_KEY_SIZE

#: The shared signed-envelope machinery bound to this store's magic, key file
#: name, and identity domain. Every envelope operation in this module delegates
#: to it.
_ENVELOPE = StoreEnvelope(
    magic=_CACHE_MAGIC,
    key_name=_HMAC_KEY_NAME,
    identity_domain=_IDENTITY_DOMAIN,
    store_label="fragment cache",
)

_HEADER_READ_LIMIT = _ENVELOPE.header_read_limit

_PACKAGE_ROOT = Path(__file__).resolve().parents[1]
#: Read once at import so the identity is stable even if the module attribute is
#: monkeypatched later.
_REGEX_VERSION = regex.__version__

_SECTION_KINDS = frozenset(
    {"definitions", "moduleparameters", "localvariables", "submodules", "moduledef", "modulecode"}
)
_DEFINITIONS_KINDS = frozenset({"record", "moduletype"})
_ROOT_SHELL_CHECK_DOMAIN = b"sattline-parser:fragment-root-shell:v1\x00"

_FRAGMENT_TYPES: dict[DeclarationKind, type[object]] = {
    DeclarationKind.RECORD: DataType,
    DeclarationKind.MODULE_TYPE: ModuleTypeDef,
    DeclarationKind.MODULE: SingleModule,
    DeclarationKind.FRAME_MODULE: FrameModule,
    DeclarationKind.MODULE_INSTANCE: ModuleTypeInstance,
}

type FragmentIdentity = tuple[DeclarationKind, tuple[tuple[str, int], ...], str | None]

_DISCARD_STATS = LoadStatsTracker()


class _FragmentCacheError(ValueError):
    """A fragment cache record or state has an invalid shape."""


def _codec_version() -> int:
    """Return the AST codec version recorded in fragment cache identity.

    A caller or test may patch either this module's ``AST_CODEC_VERSION`` or the
    codec module's constant; both changes must invalidate cache keys.
    """
    if AST_CODEC_VERSION != _DEFAULT_AST_CODEC_VERSION:
        return AST_CODEC_VERSION
    return _ast_codec.AST_CODEC_VERSION


def fragment_identity(
    kind: DeclarationKind,
    qualified_path_key: Sequence[tuple[str, int]],
    instance_type_key: str | None = None,
) -> FragmentIdentity:
    """Build a canonical declaration identity with folded path and type keys.

    ``qualified_path_key`` name segments and ``instance_type_key`` are folded
    with :func:`fold_identifier` so annotations, aliases, and case changes keep
    one cache identity. Occurrence indices distinguish repeated siblings.
    """
    if isinstance(qualified_path_key, str):
        raise TypeError("fragment identity qualified_path_key must be a sequence of name and occurrence pairs")
    folded_path = tuple((fold_identifier(segment), occurrence) for segment, occurrence in qualified_path_key)
    folded_type = None if instance_type_key is None else fold_identifier(instance_type_key)
    return kind, folded_path, folded_type


def declaration_identity(declaration: ScannedDeclaration) -> FragmentIdentity:
    """Return the canonical cache identity of one scanned declaration."""
    return fragment_identity(
        declaration.kind,
        declaration.qualified_path_key,
        declaration.moduletype_name,
    )


def _empty_declarations() -> dict[FragmentIdentity, DeclarationFragment]:
    return {}


@dataclass(frozen=True, slots=True)
class FragmentCacheState:
    """One cached incremental parse state for a source path and mode.

    ``root_shell`` is a ``BasePicture`` with no sections but preserves the
    header, header info, scalar fields, trailing comments, and full range.
    ``sections`` are local-coordinate ``ModuleSection`` payloads aligned with
    ``layout.sections``. ``declarations`` maps canonical declaration identities
    to local-coordinate declaration fragment AST nodes.
    """

    layout: ScannedLayout
    root_shell: BasePicture
    sections: tuple[ModuleSection, ...] = ()
    declarations: Mapping[FragmentIdentity, DeclarationFragment] = field(default_factory=_empty_declarations)


@dataclass(frozen=True, slots=True)
class _FragmentRef:
    """Reference metadata for one cached declaration fragment record."""

    identity: FragmentIdentity
    section_index: int
    section_kind: str
    content_check: str
    datecode: int | None
    effective_datecode: int | None
    name: str


def _identity_text_for(fingerprint: str) -> str:
    return (
        f"{FRAGMENT_CACHE_VERSION}\n{__version__}\n{grammar_fingerprint()}\n"
        f"{_codec_version()}\n{FRAGMENT_COORD_VERSION}\n{_runtime_identity()}\n{fingerprint}\n"
    )


def _base_meta(role: str, code_path: Path, mode: str, fingerprint: str) -> dict[str, object]:
    return {
        "role": role,
        "path": _code_path_key(code_path),
        "mode": mode,
        "parser_version": __version__,
        "grammar": grammar_fingerprint(),
        "codec_version": _codec_version(),
        "runtime": _runtime_identity(),
        "code": fingerprint,
        "fragment_version": FRAGMENT_CACHE_VERSION,
        "coord_version": FRAGMENT_COORD_VERSION,
    }


def _layout_meta(
    code_path: Path,
    mode: str,
    fingerprint: str,
    snapshot: SourceSnapshot | None,
) -> dict[str, object]:
    if snapshot is None:
        raise _FragmentCacheError("layout metadata requires a source snapshot")
    meta = _base_meta("layout", code_path, mode, fingerprint)
    meta["mtime_ns"] = snapshot.mtime_ns
    meta["size"] = snapshot.size
    meta["sha256"] = snapshot.sha256
    return meta


def _root_meta(code_path: Path, mode: str, fingerprint: str, shell_check: str) -> dict[str, object]:
    meta = _base_meta("root-shell", code_path, mode, fingerprint)
    meta["shell_check"] = shell_check
    return meta


def _root_shell_check(root_shell: BasePicture) -> str:
    """Return a compact content check for one root shell node."""
    encoded = encode_payload(FRAGMENT_CACHE_VERSION, root_shell)
    return hashlib.sha256(_ROOT_SHELL_CHECK_DOMAIN + encoded).hexdigest()


def _qualified_path_key_meta(qualified_path_key: tuple[tuple[str, int], ...]) -> str:
    return json.dumps(list(qualified_path_key), ensure_ascii=True, separators=(",", ":"))


def _optional_int_meta(meta: dict[str, object], key: str, value: int | None) -> None:
    if value is not None:
        meta[key] = value


def _fragment_meta(
    code_path: Path,
    mode: str,
    fingerprint: str,
    ref: _FragmentRef,
) -> dict[str, object]:
    kind, qualified_path_key, instance_type = ref.identity
    meta = _base_meta("declaration", code_path, mode, fingerprint)
    meta.update(
        {
            "kind": kind.value,
            "qualified_path_key": _qualified_path_key_meta(qualified_path_key),
            "section_index": ref.section_index,
            "section_kind": ref.section_kind,
            "content_check": ref.content_check,
        }
    )
    if instance_type is not None:
        meta["instance_type_key"] = instance_type
    _optional_int_meta(meta, "datecode", ref.datecode)
    _optional_int_meta(meta, "effective_datecode", ref.effective_datecode)
    return meta


def _digest_fields(fields: Sequence[str]) -> str:
    digest = hashlib.sha256()
    for item in fields:
        encoded = item.encode("utf-8", "surrogatepass")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
    return digest.hexdigest()


def _common_key_fields(fingerprint: str) -> list[str]:
    return [
        str(FRAGMENT_CACHE_VERSION),
        __version__,
        grammar_fingerprint(),
        str(_codec_version()),
        str(FRAGMENT_COORD_VERSION),
        _runtime_identity(),
        fingerprint,
    ]


@lru_cache(maxsize=1)
def _code_fingerprint() -> str:
    """Digest every shipped parse input, including non-Python resources."""
    return compute_code_fingerprint(_PACKAGE_ROOT)


def _interpreter_version() -> str:
    return interpreter_version()


def _runtime_identity() -> str:
    """The parser stack a cached fragment depends on."""
    return compute_runtime_identity(
        lark=lark_version,
        regex_version=_REGEX_VERSION,
        python=_interpreter_version(),
    )


def _identity_digest(identity_text: str) -> str:
    return _ENVELOPE.identity_digest(identity_text)


def _code_path_key(code_path: Path) -> str:
    """A stable cache identity for a code path."""
    try:
        return str(code_path.resolve())
    except (OSError, RuntimeError):
        return str(code_path)


def _is_object_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def _as_data_dict(value: object) -> dict[object, object] | None:
    return value if _is_object_dict(value) else None


def _is_regular_file(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode)


def _safe_stat(path: Path) -> os.stat_result | None:
    try:
        return path.stat()
    except OSError:
        return None


def _extract_meta(payload: object) -> dict[str, object]:
    """Extract the string-keyed metadata dict from a fragment cache payload."""
    data = _as_data_dict(payload)
    raw_meta = data.get("meta") if data is not None else None
    meta = _as_data_dict(raw_meta) or {}
    return {key: value for key, value in meta.items() if isinstance(key, str)}


def _entry_header(payload: object) -> bytes:
    """The signed JSON metadata header for *payload*."""
    return _ENVELOPE.entry_header(_extract_meta(payload))


# Envelope operations delegate to the shared machinery bound above. These
# module-level aliases keep the existing call sites and test seams unchanged.
_signature_matches = _ENVELOPE.signature_matches
_payload_signature_matches = _ENVELOPE.payload_signature_matches
_read_key = _ENVELOPE.read_key
_load_or_create_key = _ENVELOPE.load_or_create_key
_install_key = _ENVELOPE._install_key
_split_head = _ENVELOPE.split_head
_parse_header_object = _ENVELOPE.parse_header_object
_decode_header = _ENVELOPE.decode_header
_read_entry_header = _ENVELOPE.read_entry_header


def _verified_source_snapshot(
    path: Path,
    *,
    mtime_ns: object,
    size: object,
    digest: object,
    stats: LoadStatsTracker | None = None,
) -> SourceSnapshot | None:
    if not isinstance(mtime_ns, int) or not isinstance(size, int) or not isinstance(digest, str):
        return None
    tracker = _DISCARD_STATS if stats is None else stats
    tracker.files_stat_ed += 1
    stat_result = _safe_stat(path)
    if stat_result is None or stat_result.st_mtime_ns != mtime_ns or stat_result.st_size != size:
        return None
    try:
        raw_bytes = path.read_bytes()
    except OSError:
        return None
    tracker.bytes_read += len(raw_bytes)
    tracker.bytes_hashed += len(raw_bytes)
    actual = hashlib.sha256(raw_bytes).hexdigest()
    if not hmac.compare_digest(actual, digest):
        return None
    return SourceSnapshot(
        path=path,
        size=len(raw_bytes),
        mtime_ns=stat_result.st_mtime_ns,
        ctime_ns=stat_result.st_ctime_ns,
        sha256=actual,
    )


# ---------------------------------------------------------------------------
# Signed envelope (delegates to the shared _store_envelope machinery)
# ---------------------------------------------------------------------------


def _payload_body(payload: object) -> bytes:
    data = _as_data_dict(payload)
    if data is None:
        raise TypeError("fragment cache payload must be a mapping")
    version = data.get("version")
    if type(version) is not int:
        raise TypeError("fragment cache payload version must be an integer")
    if "record" not in data:
        raise TypeError("fragment cache payload must carry a record")
    return encode_payload(version, data.get("record"))


def _encode_entry(payload: object, key: bytes) -> bytes:
    try:
        return _ENVELOPE.encode_entry(_extract_meta(payload), _payload_body(payload), key)
    except ValueError as exc:
        raise _FragmentCacheError(str(exc)) from exc


def _write_entry(
    directory: PrivateDirectory,
    name: str,
    payload: object,
    *,
    key: bytes | None = None,
) -> None:
    _ENVELOPE.write_entry(directory, name, _extract_meta(payload), _payload_body(payload), key=key)


def _decode_signed_record(
    directory: PrivateDirectory,
    name: str,
    key: bytes,
    *,
    validate_meta: Callable[[dict[str, object]], bool],
) -> object | None:
    prefix = directory.read_prefix(name, _HEADER_READ_LIMIT)
    if prefix is None:
        return None
    head = _ENVELOPE.split_head(prefix)
    if head is None:
        return None
    header_signature, payload_signature, header_bytes = head
    if not _ENVELOPE.signature_matches(header_signature, key, header_bytes):
        return None
    header = _ENVELOPE.parse_header_object(header_bytes)
    if header is None:
        return None
    try:
        if not validate_meta(header):
            return None
    except Exception:  # noqa: BLE001 - a bad cache header is a miss
        return None
    payload_offset = _ENVELOPE.payload_offset(header_bytes)
    payload = directory.read_from(name, payload_offset)
    if payload is None:
        return None
    if not _ENVELOPE.payload_signature_matches(payload_signature, key, header_bytes, payload):
        return None
    try:
        return decode_payload(payload, expected_version=FRAGMENT_CACHE_VERSION, validate=False)
    except Exception:  # noqa: BLE001 - a bad cache payload is a miss, never a failure
        return None


# ---------------------------------------------------------------------------
# Plain serialization of scanned layout data
# ---------------------------------------------------------------------------


def _expect_mapping(value: object, keys: tuple[str, ...], label: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise _FragmentCacheError(f"{label} must be a mapping")
    result: dict[str, object] = {}
    for key, item in cast(dict[object, object], value).items():
        if not isinstance(key, str) or key not in keys:
            raise _FragmentCacheError(f"{label} has an unexpected key")
        result[key] = item
    if len(result) != len(keys):
        raise _FragmentCacheError(f"{label} is missing a key")
    return result


def _expect_str(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise _FragmentCacheError(f"{label} must be a string")
    return value


def _expect_int(value: object, label: str) -> int:
    if type(value) is not int:
        raise _FragmentCacheError(f"{label} must be an integer")
    return value


def _expect_optional_int(value: object, label: str) -> int | None:
    if value is None:
        return None
    return _expect_int(value, label)


def _expect_optional_str(value: object, label: str) -> str | None:
    if value is None:
        return None
    return _expect_str(value, label)


def _is_object_sequence(value: object) -> TypeGuard[list[object] | tuple[object, ...]]:
    return isinstance(value, (list, tuple))


def _expect_sequence(value: object, label: str) -> list[object] | tuple[object, ...]:
    if not _is_object_sequence(value):
        raise _FragmentCacheError(f"{label} must be a sequence")
    return value


def _expect_str_tuple(value: object, label: str) -> tuple[str, ...]:
    items = _expect_sequence(value, label)
    return tuple(_expect_str(item, label) for item in items)


def _expect_qualified_path_tuple(value: object, label: str) -> tuple[tuple[str, int], ...]:
    items = _expect_sequence(value, label)
    result: list[tuple[str, int]] = []
    for item in items:
        pair = _expect_sequence(item, label)
        if len(pair) != 2:
            raise _FragmentCacheError(f"{label} entries must be name and occurrence pairs")
        occurrence = _expect_int(pair[1], label)
        if occurrence < 0:
            raise _FragmentCacheError(f"{label} occurrence indices must be non-negative")
        result.append((_expect_str(pair[0], label), occurrence))
    return tuple(result)


def _declaration_to_plain(declaration: ScannedDeclaration) -> dict[str, object]:
    return {
        "kind": declaration.kind.value,
        "name": declaration.name,
        "path_key": list(declaration.path_key),
        "qualified_path_key": list(declaration.qualified_path_key),
        "path_spelling": list(declaration.path_spelling),
        "start": declaration.start,
        "end": declaration.end,
        "datecode": declaration.datecode,
        "moduletype_name": declaration.moduletype_name,
        "children": [_declaration_to_plain(child) for child in declaration.children],
        "section_index": declaration.section_index,
    }


_DECLARATION_KEYS = (
    "kind",
    "name",
    "path_key",
    "qualified_path_key",
    "path_spelling",
    "start",
    "end",
    "datecode",
    "moduletype_name",
    "children",
    "section_index",
)


def _declaration_from_plain(value: object) -> ScannedDeclaration:
    data = _expect_mapping(value, _DECLARATION_KEYS, "scanned declaration")
    kind_value = _expect_str(data["kind"], "scanned declaration kind")
    try:
        kind = DeclarationKind(kind_value)
    except ValueError as exc:
        raise _FragmentCacheError("scanned declaration kind is unknown") from exc
    children_value = _expect_sequence(data["children"], "scanned declaration children")
    children = tuple(_declaration_from_plain(child) for child in children_value)
    return ScannedDeclaration(
        kind=kind,
        name=_expect_str(data["name"], "scanned declaration name"),
        path_key=_expect_str_tuple(data["path_key"], "scanned declaration path_key"),
        qualified_path_key=_expect_qualified_path_tuple(
            data["qualified_path_key"],
            "scanned declaration qualified_path_key",
        ),
        path_spelling=_expect_str_tuple(data["path_spelling"], "scanned declaration path_spelling"),
        start=_expect_int(data["start"], "scanned declaration start"),
        end=_expect_int(data["end"], "scanned declaration end"),
        datecode=_expect_optional_int(data["datecode"], "scanned declaration datecode"),
        moduletype_name=_expect_optional_str(data["moduletype_name"], "scanned declaration moduletype_name"),
        children=children,
        section_index=_expect_int(data["section_index"], "scanned declaration section_index"),
    )


_SECTION_KEYS = (
    "kind",
    "definitions_kind",
    "start",
    "end",
    "content_check",
    "head_check",
    "gap_checks",
    "declarations",
)


def _section_to_plain(section: ScannedSection) -> dict[str, object]:
    return {
        "kind": section.kind,
        "definitions_kind": section.definitions_kind,
        "start": section.start,
        "end": section.end,
        "content_check": section.content_check,
        "head_check": section.head_check,
        "gap_checks": list(section.gap_checks),
        "declarations": [_declaration_to_plain(declaration) for declaration in section.declarations],
    }


def _section_from_plain(value: object) -> ScannedSection:
    data = _expect_mapping(value, _SECTION_KEYS, "scanned section")
    kind = _expect_str(data["kind"], "scanned section kind")
    if kind not in _SECTION_KINDS:
        raise _FragmentCacheError("scanned section kind is unknown")
    definitions_kind = _expect_optional_str(data["definitions_kind"], "scanned section definitions_kind")
    if definitions_kind is not None and definitions_kind not in _DEFINITIONS_KINDS:
        raise _FragmentCacheError("scanned section definitions_kind is unknown")
    declarations_value = _expect_sequence(data["declarations"], "scanned section declarations")
    declarations = tuple(_declaration_from_plain(item) for item in declarations_value)
    return ScannedSection(
        kind=cast("SectionKind", kind),
        definitions_kind=cast("DefinitionsKind | None", definitions_kind),
        start=_expect_int(data["start"], "scanned section start"),
        end=_expect_int(data["end"], "scanned section end"),
        content_check=_expect_str(data["content_check"], "scanned section content_check"),
        head_check=_expect_str(data["head_check"], "scanned section head_check"),
        gap_checks=_expect_str_tuple(data["gap_checks"], "scanned section gap_checks"),
        declarations=declarations,
    )


_LAYOUT_KEYS = (
    "root_body_start",
    "header_end",
    "header_prefix_check",
    "root_header_check",
    "sections",
    "footer_start",
    "footer_check",
    "file_end",
    "unsafe_reason",
)


def _layout_to_plain(layout: ScannedLayout) -> dict[str, object]:
    return {
        "root_body_start": layout.root_body_start,
        "header_end": layout.header_end,
        "header_prefix_check": layout.header_prefix_check,
        "root_header_check": layout.root_header_check,
        "sections": [_section_to_plain(section) for section in layout.sections],
        "footer_start": layout.footer_start,
        "footer_check": layout.footer_check,
        "file_end": layout.file_end,
        "unsafe_reason": layout.unsafe_reason,
    }


def _layout_from_plain(value: object) -> ScannedLayout:
    data = _expect_mapping(value, _LAYOUT_KEYS, "scanned layout")
    sections_value = _expect_sequence(data["sections"], "scanned layout sections")
    sections = tuple(_section_from_plain(item) for item in sections_value)
    return ScannedLayout(
        root_body_start=_expect_int(data["root_body_start"], "scanned layout root_body_start"),
        header_end=_expect_int(data["header_end"], "scanned layout header_end"),
        header_prefix_check=_expect_str(data["header_prefix_check"], "scanned layout header_prefix_check"),
        root_header_check=_expect_str(data["root_header_check"], "scanned layout root_header_check"),
        sections=sections,
        footer_start=_expect_int(data["footer_start"], "scanned layout footer_start"),
        footer_check=_expect_str(data["footer_check"], "scanned layout footer_check"),
        file_end=_expect_int(data["file_end"], "scanned layout file_end"),
        unsafe_reason=_expect_optional_str(data["unsafe_reason"], "scanned layout unsafe_reason"),
    )


# ---------------------------------------------------------------------------
# Reference and state validation
# ---------------------------------------------------------------------------


def _identity_from_plain(
    kind_value: object,
    qualified_path_value: object,
    instance_value: object,
) -> FragmentIdentity:
    kind_str = _expect_str(kind_value, "fragment reference kind")
    try:
        kind = DeclarationKind(kind_str)
    except ValueError as exc:
        raise _FragmentCacheError("fragment reference kind is unknown") from exc
    qualified_path_key = _expect_qualified_path_tuple(
        qualified_path_value,
        "fragment reference qualified_path_key",
    )
    instance_type = _expect_optional_str(instance_value, "fragment reference instance_type_key")
    return kind, qualified_path_key, instance_type


_REF_KEYS = (
    "kind",
    "qualified_path_key",
    "instance_type_key",
    "section_index",
    "section_kind",
    "content_check",
    "datecode",
    "effective_datecode",
    "name",
)


def _ref_to_plain(ref: _FragmentRef) -> dict[str, object]:
    kind, qualified_path_key, instance_type = ref.identity
    return {
        "kind": kind.value,
        "qualified_path_key": list(qualified_path_key),
        "instance_type_key": instance_type,
        "section_index": ref.section_index,
        "section_kind": ref.section_kind,
        "content_check": ref.content_check,
        "datecode": ref.datecode,
        "effective_datecode": ref.effective_datecode,
        "name": ref.name,
    }


def _ref_from_plain(value: object) -> _FragmentRef:
    data = _expect_mapping(value, _REF_KEYS, "fragment reference")
    identity = _identity_from_plain(
        data["kind"],
        data["qualified_path_key"],
        data["instance_type_key"],
    )
    return _FragmentRef(
        identity=identity,
        section_index=_expect_int(data["section_index"], "fragment reference section_index"),
        section_kind=_expect_str(data["section_kind"], "fragment reference section_kind"),
        content_check=_expect_str(data["content_check"], "fragment reference content_check"),
        datecode=_expect_optional_int(data["datecode"], "fragment reference datecode"),
        effective_datecode=_expect_optional_int(
            data["effective_datecode"],
            "fragment reference effective_datecode",
        ),
        name=_expect_str(data["name"], "fragment reference name"),
    )


def _top_level_declarations(
    layout: ScannedLayout,
) -> dict[FragmentIdentity, tuple[int, ScannedSection, ScannedDeclaration]]:
    result: dict[FragmentIdentity, tuple[int, ScannedSection, ScannedDeclaration]] = {}
    for section_index, section in enumerate(layout.sections):
        for declaration in section.declarations:
            identity = declaration_identity(declaration)
            if identity in result:
                raise _FragmentCacheError("duplicate top-level declaration identity")
            result[identity] = (section_index, section, declaration)
    return result


def _validate_declaration_node(
    identity: FragmentIdentity,
    node: object,
    declaration: ScannedDeclaration,
) -> None:
    kind = identity[0]
    expected_type = _FRAGMENT_TYPES.get(kind)
    if expected_type is None or not isinstance(node, expected_type):
        raise _FragmentCacheError("declaration fragment node does not match its identity kind")
    if kind is DeclarationKind.MODULE_INSTANCE:
        if declaration.datecode is not None or declaration.moduletype_name is None:
            raise _FragmentCacheError("module instance fragment has unexpected datecode or type metadata")
        return
    node_datecode = cast("DataType | ModuleTypeDef | SingleModule | FrameModule", node).datecode
    if node_datecode != declaration.datecode:
        raise _FragmentCacheError("declaration fragment datecode does not match the scanned declaration")
    node_effective = cast("DataType | ModuleTypeDef | SingleModule | FrameModule", node).effective_datecode
    if node_effective != effective_datecode(declaration.datecode):
        raise _FragmentCacheError("declaration fragment effective datecode does not match")


def _validate_state_input(state: FragmentCacheState) -> None:
    if list(state.root_shell.sections):
        raise _FragmentCacheError("fragment cache state root shell must be a sectionless BasePicture")
    if len(state.sections) != len(state.layout.sections):
        raise _FragmentCacheError("fragment cache state sections must align with layout.sections")
    for section, scanned in zip(state.sections, state.layout.sections, strict=True):
        if section.kind != scanned.kind or section.definitions_kind != scanned.definitions_kind:
            raise _FragmentCacheError("fragment cache state section kind does not match its layout section")


def _coerce_identity(value: object) -> FragmentIdentity:
    if not isinstance(value, tuple):
        raise _FragmentCacheError("fragment identity must be a three-item tuple")
    items = cast("tuple[object, ...]", value)
    if len(items) != 3:
        raise _FragmentCacheError("fragment identity must be a three-item tuple")
    raw_kind, raw_path, raw_instance = items
    if not isinstance(raw_kind, DeclarationKind):
        raise _FragmentCacheError("fragment identity kind must be a DeclarationKind")
    if not isinstance(raw_path, tuple):
        raise _FragmentCacheError("fragment identity qualified_path_key must be a tuple of pairs")
    raw_path_items = cast("tuple[object, ...]", raw_path)
    qualified_path_key = _expect_qualified_path_tuple(raw_path_items, "fragment identity qualified_path_key")
    if raw_instance is not None and not isinstance(raw_instance, str):
        raise _FragmentCacheError("fragment identity instance_type_key must be a string or None")
    return raw_kind, qualified_path_key, raw_instance


def _build_refs(
    cache: FragmentASTCache,
    code_path: Path,
    mode: str,
    state: FragmentCacheState,
) -> list[_FragmentRef]:
    top_level = _top_level_declarations(state.layout)
    refs: list[_FragmentRef] = []
    seen: set[FragmentIdentity] = set()
    for raw_key, node in state.declarations.items():
        identity = _coerce_identity(raw_key)
        canonical = fragment_identity(identity[0], identity[1], identity[2])
        if identity in seen:
            raise _FragmentCacheError("duplicate declaration identity in fragment cache state")
        seen.add(identity)
        found = top_level.get(canonical)
        if found is None:
            raise _FragmentCacheError("fragment cache state declaration is not in the scanned layout")
        section_index, section, declaration = found
        _validate_declaration_node(identity, node, declaration)
        ref_without_name = _FragmentRef(
            identity=identity,
            section_index=section_index,
            section_kind=section.kind,
            content_check=section.content_check,
            datecode=declaration.datecode,
            effective_datecode=effective_datecode(declaration.datecode),
            name="",
        )
        name = cache.fragment_entry_name(code_path, mode, ref_without_name)
        refs.append(
            _FragmentRef(
                identity=identity,
                section_index=section_index,
                section_kind=section.kind,
                content_check=section.content_check,
                datecode=declaration.datecode,
                effective_datecode=effective_datecode(declaration.datecode),
                name=name,
            )
        )
    refs.sort(
        key=lambda ref: (
            ref.identity[0].value,
            ref.identity[1],
            ref.identity[2] or "",
        )
    )
    return refs


# ---------------------------------------------------------------------------
# Cache handle
# ---------------------------------------------------------------------------


class FragmentASTCache:
    """Per-path incremental layout and fragment AST cache.

    The backing store lives under ``<cache_dir>/fragments`` with its own signed
    envelope magic and cache identity. A read-only handle never creates a
    directory or key, prunes, touches, or writes entries. Writes from a normal
    handle are fail-closed: any validation, encoding, key, or filesystem failure
    returns ``False`` from :meth:`save_state` instead of raising.
    """

    def __init__(
        self,
        cache_dir: Path,
        *,
        max_entries: int = MAX_FRAGMENT_CACHE_ENTRIES,
        read_only: bool = False,
    ) -> None:
        self._lock = threading.RLock()
        self._enabled = False
        self._read_only = read_only
        self._max_entries = max(0, max_entries)
        self._startup_pruned_entries = 0
        self._hits = 0
        self._misses = 0
        self._fingerprint = ""
        self._identity = ""
        self._stats = _DISCARD_STATS
        self._writes_since_cap = 0
        self._root: PrivateDirectory | None = None
        self._directory: PrivateDirectory | None = None
        self._keys = StoreKeyCache(_ENVELOPE)
        try:
            expanded = Path(cache_dir).expanduser().resolve()
        except (OSError, RuntimeError):
            expanded = Path(cache_dir).expanduser()
        self.cache_dir = expanded / _KEY_DIR_NAME
        try:
            root = PrivateDirectory.open(expanded, create=not read_only)
        except OSError:
            return
        if root is None:
            return
        directory = PrivateDirectory.child(root, _KEY_DIR_NAME, create=not read_only)
        if directory is None:
            root.close()
            return
        self._root = root
        self._directory = directory
        self.cache_dir = directory.path
        try:
            self._fingerprint = _code_fingerprint()
        except OSError:
            self._disable()
            return
        self._identity = _identity_digest(self._identity_text())
        self._enabled = True
        if self._read_only:
            return
        try:
            self._startup_pruned_entries = self._initial_prune(directory)
        except OSError:
            self._disable()

    @property
    def enabled(self) -> bool:
        """Whether the cache could establish a private, user-owned directory."""
        with self._lock:
            return self._enabled

    @property
    def read_only(self) -> bool:
        """Whether this handle reads entries and never writes or maintains them."""
        return self._read_only

    @property
    def hits(self) -> int:
        """Cache state reads that returned a valid state so far."""
        with self._lock:
            return self._hits

    @property
    def misses(self) -> int:
        """Cache state reads that found no usable state so far."""
        with self._lock:
            return self._misses

    def bind_stats(self, stats: LoadStatsTracker) -> None:
        """Attach the load tracker that receives source-proof read work."""
        with self._lock:
            self._stats = stats

    def _identity_text(self) -> str:
        return _identity_text_for(self._fingerprint)

    def close(self) -> None:
        """Release this handle's descriptors; further operations are refused."""
        with self._lock:
            self._disable()

    def _disable(self) -> None:
        with self._lock:
            self._enabled = False
            self._keys.clear()
            if self._directory is not None:
                self._directory.close()
            if self._root is not None:
                self._root.close()

    def revalidate(self) -> bool:
        """Whether the held directory still matches the identity it opened."""
        with self._lock:
            return self._ready_directory() is not None

    def _ready_directory(self) -> PrivateDirectory | None:
        directory = self._directory
        if not self._enabled or directory is None:
            return None
        if not directory.revalidate():
            self._disable()
            return None
        return directory

    def _directory_key(self, directory: PrivateDirectory, *, create: bool = False) -> bytes | None:
        return self._keys.key(directory, create=create)

    def _layout_entry_name(self, code_path: Path, mode: str) -> str:
        digest = _digest_fields(["layout", _code_path_key(code_path), mode, *_common_key_fields(self._fingerprint)])
        return f"{self._identity}-{digest}{_ENTRY_SUFFIX}"

    def _root_entry_name(self, code_path: Path, mode: str, shell_check: str) -> str:
        digest = _digest_fields(
            [
                "root-shell",
                _code_path_key(code_path),
                mode,
                shell_check,
                *_common_key_fields(self._fingerprint),
            ]
        )
        return f"{self._identity}-{digest}{_ENTRY_SUFFIX}"

    def fragment_entry_name(self, code_path: Path, mode: str, ref: _FragmentRef) -> str:
        kind, qualified_path_key, instance_type = ref.identity
        fields = [
            "declaration",
            _code_path_key(code_path),
            mode,
            kind.value,
            _qualified_path_key_meta(qualified_path_key),
            "" if instance_type is None else instance_type,
            "" if ref.datecode is None else str(ref.datecode),
            "" if ref.effective_datecode is None else str(ref.effective_datecode),
            str(ref.section_index),
            ref.section_kind,
            ref.content_check,
            *_common_key_fields(self._fingerprint),
        ]
        return f"{self._identity}-{_digest_fields(fields)}{_ENTRY_SUFFIX}"

    def _base_meta_matches(
        self,
        meta: dict[str, object],
        role: str,
        code_path: Path,
        mode: str,
    ) -> bool:
        return (
            meta.get("role") == role
            and meta.get("path") == _code_path_key(code_path)
            and meta.get("mode") == mode
            and meta.get("parser_version") == __version__
            and meta.get("grammar") == grammar_fingerprint()
            and meta.get("codec_version") == _codec_version()
            and meta.get("runtime") == _runtime_identity()
            and meta.get("code") == self._fingerprint
            and meta.get("fragment_version") == FRAGMENT_CACHE_VERSION
            and meta.get("coord_version") == FRAGMENT_COORD_VERSION
        )

    def _layout_meta_matches(
        self,
        meta: dict[str, object],
        code_path: Path,
        mode: str,
        *,
        verify_source_snapshot: bool = True,
    ) -> bool:
        if not self._base_meta_matches(meta, "layout", code_path, mode):
            return False
        mtime = meta.get("mtime_ns")
        size = meta.get("size")
        digest = meta.get("sha256")
        if type(mtime) is not int or type(size) is not int or not isinstance(digest, str):
            return False
        if not verify_source_snapshot:
            return True
        return (
            _verified_source_snapshot(
                code_path,
                mtime_ns=mtime,
                size=size,
                digest=digest,
                stats=self._stats,
            )
            is not None
        )

    def _root_meta_matches(
        self,
        meta: dict[str, object],
        code_path: Path,
        mode: str,
        shell_check: str,
    ) -> bool:
        return self._base_meta_matches(meta, "root-shell", code_path, mode) and meta.get("shell_check") == shell_check

    def _optional_int_meta_matches(self, meta: dict[str, object], key: str, expected: int | None) -> bool:
        value = meta.get(key)
        if expected is None:
            return value is None
        return type(value) is int and value == expected

    def _optional_str_meta_matches(self, meta: dict[str, object], key: str, expected: str | None) -> bool:
        value = meta.get(key)
        if expected is None:
            return value is None
        return isinstance(value, str) and value == expected

    def _fragment_meta_matches(
        self,
        meta: dict[str, object],
        code_path: Path,
        mode: str,
        ref: _FragmentRef,
    ) -> bool:
        if not self._base_meta_matches(meta, "declaration", code_path, mode):
            return False
        kind, qualified_path_key, instance_type = ref.identity
        return (
            meta.get("kind") == kind.value
            and meta.get("qualified_path_key") == _qualified_path_key_meta(qualified_path_key)
            and self._optional_str_meta_matches(meta, "instance_type_key", instance_type)
            and self._optional_int_meta_matches(meta, "datecode", ref.datecode)
            and self._optional_int_meta_matches(meta, "effective_datecode", ref.effective_datecode)
            and type(meta.get("section_index")) is int
            and meta.get("section_index") == ref.section_index
            and meta.get("section_kind") == ref.section_kind
            and meta.get("content_check") == ref.content_check
        )

    def load_state(self, code_path: Path, mode: str) -> FragmentCacheState | None:
        """Return the validated incremental state for ``code_path``/``mode``.

        Any missing, corrupt, version-mismatched, or mismatched layout, root
        shell, or referenced fragment record returns ``None``; partial state is
        never returned.
        """
        return self._load_state_locked(code_path, mode, verify_source_snapshot=True)

    def load_state_for_reparse(self, code_path: Path, mode: str) -> FragmentCacheState | None:
        """Return a validated state whose source snapshot may be stale.

        Incremental parsing after an edit needs the previous layout record even
        though the file on disk no longer matches its snapshot. Every layout,
        root-shell, and fragment record is still verified; only the on-disk
        source snapshot comparison is skipped.
        """
        return self._load_state_locked(code_path, mode, verify_source_snapshot=False)

    def _load_state_locked(
        self,
        code_path: Path,
        mode: str,
        *,
        verify_source_snapshot: bool,
    ) -> FragmentCacheState | None:
        with self._lock:
            if not self._enabled:
                return None
            try:
                state = self._load_state_validated(
                    code_path,
                    mode,
                    verify_source_snapshot=verify_source_snapshot,
                )
            except Exception:  # noqa: BLE001 - cache corruption is always a miss
                state = None
            if state is None:
                self._misses += 1
            else:
                self._hits += 1
            return state

    def _load_ref_record(
        self,
        directory: PrivateDirectory,
        key: bytes,
        code_path: Path,
        mode: str,
        ref: _FragmentRef,
    ) -> object | None:
        return _decode_signed_record(
            directory,
            ref.name,
            key,
            validate_meta=lambda meta: self._fragment_meta_matches(meta, code_path, mode, ref),
        )

    def _verify_ref_against_layout(
        self,
        ref: _FragmentRef,
        layout: ScannedLayout,
        top_level: Mapping[FragmentIdentity, tuple[int, ScannedSection, ScannedDeclaration]],
        code_path: Path,
        mode: str,
    ) -> ScannedDeclaration:
        canonical = fragment_identity(ref.identity[0], ref.identity[1], ref.identity[2])
        found = top_level.get(canonical)
        if found is None:
            raise _FragmentCacheError("fragment reference identity is not in the layout")
        section_index, section, declaration = found
        if ref.section_index != section_index:
            raise _FragmentCacheError("fragment reference section index does not match the layout")
        if ref.section_kind != section.kind or ref.content_check != section.content_check:
            raise _FragmentCacheError("fragment reference section metadata does not match the layout")
        if ref.datecode != declaration.datecode:
            raise _FragmentCacheError("fragment reference datecode does not match the layout")
        if ref.effective_datecode != effective_datecode(declaration.datecode):
            raise _FragmentCacheError("fragment reference effective datecode does not match the layout")
        if ref.name != self.fragment_entry_name(code_path, mode, ref):
            raise _FragmentCacheError("fragment reference entry name does not match its metadata")
        return declaration

    def _load_refs(
        self,
        directory: PrivateDirectory,
        key: bytes,
        code_path: Path,
        mode: str,
        layout: ScannedLayout,
        raw_refs: Sequence[object],
    ) -> tuple[dict[FragmentIdentity, DeclarationFragment], list[str]]:
        top_level = _top_level_declarations(layout)
        declarations: dict[FragmentIdentity, DeclarationFragment] = {}
        names: list[str] = []
        for raw_ref in raw_refs:
            ref = _ref_from_plain(raw_ref)
            declaration = self._verify_ref_against_layout(ref, layout, top_level, code_path, mode)
            if ref.identity in declarations:
                raise _FragmentCacheError("duplicate fragment reference identity")
            node = self._load_ref_record(directory, key, code_path, mode, ref)
            if node is None:
                raise _FragmentCacheError("referenced fragment record is missing or invalid")
            _validate_declaration_node(ref.identity, node, declaration)
            declarations[ref.identity] = cast("DeclarationFragment", node)
            names.append(ref.name)
        return declarations, names

    def _load_sections(self, raw_sections: object, layout: ScannedLayout) -> tuple[ModuleSection, ...]:
        items = _expect_sequence(raw_sections, "layout sections payload")
        if len(items) != len(layout.sections):
            raise _FragmentCacheError("layout sections payload is not aligned with the layout")
        sections: list[ModuleSection] = []
        for item, scanned in zip(items, layout.sections, strict=True):
            if not isinstance(item, ModuleSection):
                raise _FragmentCacheError("layout section payload must be a ModuleSection")
            if item.kind != scanned.kind or item.definitions_kind != scanned.definitions_kind:
                raise _FragmentCacheError("layout section payload kind does not match the layout")
            sections.append(item)
        return tuple(sections)

    def _load_root_shell(
        self,
        directory: PrivateDirectory,
        key: bytes,
        code_path: Path,
        mode: str,
        root_ref_value: object,
    ) -> tuple[BasePicture, str]:
        data = _expect_mapping(
            root_ref_value,
            ("role", "path", "mode", "shell_check", "entry"),
            "root shell reference",
        )
        if data["role"] != "root-shell" or data["path"] != _code_path_key(code_path) or data["mode"] != mode:
            raise _FragmentCacheError("root shell reference metadata does not match this handle")
        shell_check = _expect_str(data["shell_check"], "root shell reference shell_check")
        expected_name = self._root_entry_name(code_path, mode, shell_check)
        if data["entry"] != expected_name:
            raise _FragmentCacheError("root shell reference entry name does not match")
        node = _decode_signed_record(
            directory,
            expected_name,
            key,
            validate_meta=lambda meta: self._root_meta_matches(meta, code_path, mode, shell_check),
        )
        if not isinstance(node, BasePicture) or list(node.sections):
            raise _FragmentCacheError("root shell record must be a sectionless BasePicture")
        if _root_shell_check(node) != shell_check:
            raise _FragmentCacheError("root shell content does not match its reference")
        return node, expected_name

    def _load_state_validated(
        self,
        code_path: Path,
        mode: str,
        *,
        verify_source_snapshot: bool = True,
    ) -> FragmentCacheState | None:
        directory = self._ready_directory()
        if directory is None:
            return None
        key = self._directory_key(directory)
        if key is None:
            return None
        layout_name = self._layout_entry_name(code_path, mode)
        record = _decode_signed_record(
            directory,
            layout_name,
            key,
            validate_meta=lambda meta: self._layout_meta_matches(
                meta,
                code_path,
                mode,
                verify_source_snapshot=verify_source_snapshot,
            ),
        )
        if record is None:
            return None
        data = _expect_mapping(
            record,
            ("layout", "sections", "root_shell_ref", "fragment_refs"),
            "layout record",
        )
        layout = _layout_from_plain(data["layout"])
        sections = self._load_sections(data["sections"], layout)
        root_shell, root_name = self._load_root_shell(
            directory,
            key,
            code_path,
            mode,
            data["root_shell_ref"],
        )
        raw_refs = _expect_sequence(data["fragment_refs"], "layout fragment references")
        declarations, fragment_names = self._load_refs(
            directory,
            key,
            code_path,
            mode,
            layout,
            raw_refs,
        )
        if not self._read_only:
            for name in (layout_name, root_name, *fragment_names):
                directory.touch(name)
        return FragmentCacheState(
            layout=layout,
            root_shell=root_shell,
            sections=sections,
            declarations=declarations,
        )

    def save_state(
        self,
        code_path: Path,
        mode: str,
        state: FragmentCacheState,
        *,
        snapshot: SourceSnapshot | None = None,
    ) -> bool:
        """Store *state* for ``code_path``/``mode``, returning whether it was stored.

        A disabled or read-only handle never writes. Invalid state, encoding
        failures, missing key material, and filesystem failures return ``False``
        and never raise. The layout record is written last so a failed write
        cannot point a new layout at incomplete fragment records.
        """
        with self._lock:
            if not self._enabled or self._read_only:
                return False
            try:
                return self._save_state_validated(code_path, mode, state, snapshot)
            except Exception:  # noqa: BLE001 - a cache write failure must not fail a load
                return False

    def _save_state_validated(
        self,
        code_path: Path,
        mode: str,
        state: FragmentCacheState,
        snapshot: SourceSnapshot | None,
    ) -> bool:
        directory = self._ready_directory()
        if directory is None:
            return False
        _validate_state_input(state)
        refs = _build_refs(self, code_path, mode, state)
        effective_snapshot = snapshot if snapshot is not None else source_snapshot(code_path)
        if effective_snapshot is None:
            return False
        key = self._directory_key(directory, create=True)
        if key is None:
            return False
        root_check = _root_shell_check(state.root_shell)
        root_name = self._root_entry_name(code_path, mode, root_check)
        _write_entry(
            directory,
            root_name,
            {
                "version": FRAGMENT_CACHE_VERSION,
                "meta": _root_meta(code_path, mode, self._fingerprint, root_check),
                "record": state.root_shell,
            },
            key=key,
        )
        writes = 1
        for ref in refs:
            node = state.declarations[ref.identity]
            _write_entry(
                directory,
                ref.name,
                {
                    "version": FRAGMENT_CACHE_VERSION,
                    "meta": _fragment_meta(code_path, mode, self._fingerprint, ref),
                    "record": node,
                },
                key=key,
            )
            writes += 1
        layout_name = self._layout_entry_name(code_path, mode)
        _write_entry(
            directory,
            layout_name,
            {
                "version": FRAGMENT_CACHE_VERSION,
                "meta": _layout_meta(code_path, mode, self._fingerprint, effective_snapshot),
                "record": {
                    "layout": _layout_to_plain(state.layout),
                    "sections": list(state.sections),
                    "root_shell_ref": {
                        "role": "root-shell",
                        "path": _code_path_key(code_path),
                        "mode": mode,
                        "shell_check": root_check,
                        "entry": root_name,
                    },
                    "fragment_refs": [_ref_to_plain(ref) for ref in refs],
                },
            },
            key=key,
        )
        writes += 1
        self._writes_since_cap += writes
        if self._writes_since_cap >= self._cap_check_interval():
            self._writes_since_cap = 0
            with contextlib.suppress(OSError):
                self._enforce_entry_cap()
        return True

    # ------------------------------------------------------------------
    # Maintenance
    # ------------------------------------------------------------------

    def _cap_check_interval(self) -> int:
        return max(1, min(_MAX_CAP_CHECK_INTERVAL, self._max_entries // 8))

    def _initial_prune(self, directory: PrivateDirectory) -> int:
        marker = directory.read(_IDENTITY_MARKER_NAME)
        try:
            if marker is not None and marker.decode("ascii") == self._identity_text():
                return self._prune_temporary_files() + self._enforce_entry_cap()
        except UnicodeDecodeError:
            pass
        return self.prune_stale_entries()

    def _prune_temporary_files(self) -> int:
        if not self._enabled or self._read_only or self._directory is None:
            return 0
        removed = 0
        for name in self._directory.names():
            if not name.endswith(TEMP_SUFFIX):
                continue
            info = self._directory.stat(name)
            if info is None or not stat.S_ISREG(info.st_mode):
                continue
            if temp_file_is_abandoned(self.cache_dir / name) and self._directory.unlink(name):
                removed += 1
        return removed

    def _enforce_entry_cap(self) -> int:
        directory = self._directory
        if not self._enabled or self._read_only or directory is None:
            return 0
        names = [name for name in directory.names() if name.endswith(_ENTRY_SUFFIX)]
        if len(names) <= self._max_entries:
            return 0
        entries: list[tuple[int, str]] = []
        for name in names:
            info = directory.stat(name)
            if info is None or not stat.S_ISREG(info.st_mode):
                continue
            entries.append((info.st_mtime_ns, name))
        excess = len(entries) - self._max_entries
        if excess <= 0:
            return 0
        entries.sort()
        return sum(1 for _, name in entries[:excess] if directory.unlink(name))

    def _prune_vanished_sources(self) -> int:
        directory = self._directory
        if not self._enabled or self._read_only or directory is None:
            return 0
        prefix = f"{self._identity}-"
        removed = 0
        key = self._directory_key(directory)
        if key is None:
            return 0
        for name in directory.names():
            if not name.startswith(prefix) or not name.endswith(_ENTRY_SUFFIX):
                continue
            header = _read_entry_header(directory, name, key=key)
            if header is None:
                continue
            source = header.get("path")
            if not isinstance(source, str) or _is_regular_file(Path(source)):
                continue
            if directory.unlink(name):
                removed += 1
        return removed

    def prune_stale_entries(self) -> int:
        """Remove foreign-identity, vanished-source, temporary, and excess entries."""
        if self._read_only:
            return 0
        with self._lock:
            directory = self._ready_directory()
            if directory is None:
                return 0
            removed = self._prune_temporary_files()
            prefix = f"{self._identity}-"
            cutoff = time.time() - _FOREIGN_IDENTITY_MAX_AGE_SECONDS
            for name in directory.names():
                if not name.endswith(_ENTRY_SUFFIX) or name.startswith(prefix):
                    continue
                info = directory.stat(name)
                if info is None or not stat.S_ISREG(info.st_mode) or info.st_mtime > cutoff:
                    continue
                if directory.unlink(name):
                    removed += 1
            removed += self._prune_vanished_sources()
            removed += self._enforce_entry_cap()
            with contextlib.suppress(OSError):
                directory.write_atomic(_IDENTITY_MARKER_NAME, self._identity_text().encode("ascii"))
            return removed

    def drain_startup_pruned_entries(self) -> int:
        """Return (and reset) the count of entries pruned at construction time."""
        with self._lock:
            removed = self._startup_pruned_entries
            self._startup_pruned_entries = 0
            return removed
