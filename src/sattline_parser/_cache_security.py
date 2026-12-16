"""Platform privacy checks for the pickle-backed cache directories.

A cache directory is trusted only when the platform proves that no other user
can write it: the entries are pickles, and the HMAC key sits beside them, so a
foreign writer can replace both and plant a payload. The POSIX rule lives in
:mod:`sattline_parser.source_io`, next to the parser cache that shares it. This
module owns the Windows rule, which reads the directory's security descriptor
through :mod:`ctypes` and fails closed on anything it cannot interpret.

The access decision is a pure function (:func:`acl_is_private`) so the policy is
tested on every platform with synthetic ACEs. Only the Win32 calls that produce
that data are Windows-only.
"""

from __future__ import annotations

import ctypes
import os
import stat
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

__all__ = [
    "AccessControlEntry",
    "acl_blocks_foreign_write",
    "acl_is_private",
    "is_reparse_point",
    "windows_ancestor_is_private",
    "windows_directory_is_private",
]


class _Win32Function(Protocol):
    """One Win32 entry point loaded through ctypes."""

    argtypes: Sequence[object]
    restype: object
    __call__: Callable[..., object]


class _Win32Library(Protocol):
    """A Win32 DLL exposing entry points by name."""

    __getattr__: Callable[[str], _Win32Function]


#: ``ACCESS_ALLOWED_ACE_TYPE`` and ``ACCESS_DENIED_ACE_TYPE`` from ``winnt.h``.
_ACCESS_ALLOWED_ACE_TYPE = 0
_ACCESS_DENIED_ACE_TYPE = 1

#: ``INHERIT_ONLY_ACE``: the ACE applies to children, never to this directory.
_INHERIT_ONLY_ACE = 0x08

#: ``FILE_ATTRIBUTE_REPARSE_POINT``: a symlink, mount point, or other redirect.
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400

#: Every access-mask bit that lets a trustee modify the directory or its DACL.
_WRITE_MASK = (
    0x00000002  # FILE_WRITE_DATA
    | 0x00000004  # FILE_APPEND_DATA
    | 0x00000010  # FILE_WRITE_EA
    | 0x00000040  # FILE_DELETE_CHILD
    | 0x00000100  # FILE_WRITE_ATTRIBUTES
    | 0x00010000  # DELETE
    | 0x00040000  # WRITE_DAC
    | 0x00080000  # WRITE_OWNER
    | 0x40000000  # GENERIC_WRITE
    | 0x10000000  # GENERIC_ALL
)

#: Ancestor DACL rights that can replace or re-permission a child tree.
#: Creating a new sibling entry is not enough to replace an existing child.
_ANCESTOR_WRITE_MASK = (
    0x00000040  # FILE_DELETE_CHILD
    | 0x00010000  # DELETE
    | 0x00040000  # WRITE_DAC
    | 0x00080000  # WRITE_OWNER
    | 0x10000000  # GENERIC_ALL
)

#: Trustees that may hold a write ACE on a directory this user owns.
#:
#: ``S-1-5-18`` is LOCAL SYSTEM, ``S-1-5-32-544`` is BUILTIN\\Administrators,
#: and ``S-1-3-4`` is OWNER RIGHTS. OWNER RIGHTS is accepted because the owner
#: SID was already checked against the current user, so it resolves to this
#: user; an unverified owner is rejected before any ACE is read.
_ALLOWED_WRITE_SIDS = frozenset({"S-1-5-18", "S-1-5-32-544", "S-1-3-4"})

#: Win32 constants used by the security-descriptor reader.
_SE_FILE_OBJECT = 1
_OWNER_SECURITY_INFORMATION = 0x00000001
_DACL_SECURITY_INFORMATION = 0x00000004
_TOKEN_QUERY = 0x0008
_TOKEN_USER_CLASS = 1
_ERROR_SUCCESS = 0
_READ_CONTROL = 0x00020000
_FILE_SHARE_ALL = 0x00000007
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


@dataclass(frozen=True, slots=True)
class AccessControlEntry:
    """One ACE of a Windows DACL, reduced to what the policy needs.

    ``sid`` is the canonical string form (``S-1-5-21-...``). It is empty for an
    ACE type this module does not model, which the policy rejects.
    """

    sid: str
    mask: int
    flags: int = 0
    ace_type: int = _ACCESS_ALLOWED_ACE_TYPE


def _stat_file_attributes(info: os.stat_result) -> int:
    """The Windows file-attribute bits, absent on POSIX ``stat_result``."""
    return int(getattr(info, "st_file_attributes", 0))


def is_reparse_point(info: os.stat_result) -> bool:
    """Whether a directory entry is a symlink or another reparse point.

    ``lstat`` reports a Windows reparse point through ``st_file_attributes``;
    a POSIX symlink is visible through the mode. Either shape can redirect a
    cache write into a directory this user does not own, so both are refused.
    """
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(_stat_file_attributes(info) & _FILE_ATTRIBUTE_REPARSE_POINT)


def acl_blocks_foreign_write(
    entries: Sequence[AccessControlEntry] | None,
    user_sid: str | None,
) -> bool:
    """Whether *entries* grant no write right to a foreign trustee.

    This is the DACL half of :func:`acl_is_private`: an ancestor of a cache
    directory need not be owned by this user (system directories such as
    ``C:\\`` belong to the platform), but it must not let another user rename
    or replace the tree below it. Only an allowed ACE that carries a write bit
    can widen access, and it may name this user, LOCAL SYSTEM,
    BUILTIN\\Administrators, or OWNER RIGHTS. A denied ACE never grants
    anything, and an inherit-only ACE does not apply to the directory itself.
    """
    if entries is None or user_sid is None:
        return False
    for entry in entries:
        if entry.ace_type == _ACCESS_DENIED_ACE_TYPE:
            continue
        if entry.ace_type != _ACCESS_ALLOWED_ACE_TYPE:
            # An object or audit ACE has a shape this policy does not model.
            return False
        if entry.flags & _INHERIT_ONLY_ACE:
            continue
        if not entry.mask & _WRITE_MASK:
            continue
        if entry.sid == user_sid or entry.sid in _ALLOWED_WRITE_SIDS:
            continue
        return False
    return True


def _acl_blocks_foreign_right(
    entries: Sequence[AccessControlEntry] | None,
    user_sid: str | None,
    mask: int,
) -> bool:
    """Whether *entries* grant no *mask* right to a foreign trustee."""
    if entries is None or user_sid is None:
        return False
    for entry in entries:
        if entry.ace_type == _ACCESS_DENIED_ACE_TYPE:
            continue
        if entry.ace_type != _ACCESS_ALLOWED_ACE_TYPE:
            return False
        if entry.flags & _INHERIT_ONLY_ACE:
            continue
        if not entry.mask & mask:
            continue
        if entry.sid == user_sid or entry.sid in _ALLOWED_WRITE_SIDS:
            continue
        return False
    return True


def _acl_blocks_foreign_replace(
    entries: Sequence[AccessControlEntry] | None,
    user_sid: str | None,
) -> bool:
    """Whether *entries* block foreign replacement of a child directory."""
    return _acl_blocks_foreign_right(entries, user_sid, _ANCESTOR_WRITE_MASK)


def acl_is_private(
    owner_sid: str | None,
    entries: Sequence[AccessControlEntry] | None,
    user_sid: str | None,
) -> bool:
    """Whether an owner and DACL prove that only this user can write.

    ``entries`` is ``None`` when the directory has no DACL at all, which grants
    every trustee full access. A foreign owner is rejected before the ACEs are
    considered, then :func:`acl_blocks_foreign_write` checks the DACL.
    """
    if owner_sid is None or user_sid is None or owner_sid != user_sid:
        return False
    return acl_blocks_foreign_write(entries, user_sid)


def _windows_entry_is_real_directory(path: Path) -> bool:
    """Whether *path* lstat-s as a real directory, never a reparse point."""
    try:
        info = path.lstat()
    except (OSError, AttributeError, TypeError, ValueError, RuntimeError):
        return False
    return stat.S_ISDIR(info.st_mode) and not is_reparse_point(info)


def windows_directory_is_private(path: Path) -> bool:
    """Whether *path* is a real directory this user owns privately, on Windows.

    A reparse point is rejected before the security descriptor is read, so a
    planted link cannot redirect the check. Anything the Win32 calls cannot
    establish (a missing API, a binding error, a failed call, an unreadable
    ACE) returns ``False``: the cache is an optimisation, so an unproven
    directory disables it instead of being trusted.
    """
    if not _windows_entry_is_real_directory(path):
        return False
    try:
        return _windows_security_descriptor_is_private(path)
    except Exception:  # noqa: BLE001 - any Win32 failure is a fail-closed verdict
        return False


def windows_ancestor_is_private(path: Path) -> bool:
    """Whether an ancestor directory blocks foreign writes or replacement.

    A parent need not be owned by this user (system roots are owned by the
    platform), so this checks that it is a real directory and that its DACL
    grants write access to nobody outside this user and trusted system
    trustees. Any failure is a refusal.
    """
    if not _windows_entry_is_real_directory(path):
        return False
    try:
        return _windows_security_descriptor_is_private(path, require_owner=False)
    except Exception:  # noqa: BLE001 - any Win32 failure is a fail-closed verdict
        return False


def _windows_security_descriptor_is_private(
    path: Path,
    *,
    require_owner: bool = True,
) -> bool:  # pragma: no cover - needs Windows
    """Read the directory's owner and DACL and apply :func:`acl_is_private`."""
    owner_sid, user_sid, entries = _windows_privacy_state(path)
    if require_owner:
        return acl_is_private(owner_sid, entries, user_sid)
    return _acl_blocks_foreign_replace(entries, user_sid)


def _windows_privacy_report(
    path: Path,
) -> str:  # pragma: no cover - needs Windows
    """A one-line explanation of the Windows verdict, for diagnostics and tests.

    It names the owner SID, the token SID, and every ACE that carries a write
    bit, so a failing Windows check says which trustee widened the directory
    instead of only reporting ``False``.
    """
    owner_sid, user_sid, entries = _windows_privacy_state(path)
    verdict = acl_is_private(owner_sid, entries, user_sid)
    if entries is None:
        aces = "<no DACL>"
    else:
        aces = (
            ", ".join(
                f"{entry.sid or '<unmodelled>'}:mask=0x{entry.mask:x}:flags=0x{entry.flags:x}:type={entry.ace_type}"
                for entry in entries
                if entry.mask & _WRITE_MASK and not entry.flags & _INHERIT_ONLY_ACE
            )
            or "<no effective write ACE>"
        )
    return f"private={verdict} owner={owner_sid} user={user_sid} write_aces=[{aces}]"


def _valid_handle_value(handle: object) -> int | None:
    """The integer Win32 handle value, or ``None`` for NULL / INVALID_HANDLE_VALUE."""
    if handle is None:
        return None
    if isinstance(handle, ctypes.c_void_p):
        value = handle.value
    elif isinstance(handle, int):
        value = handle
    else:
        return None
    if value is None or value == 0 or value == _INVALID_HANDLE_VALUE:
        return None
    return value


def open_windows_directory_handle(path: Path) -> int | None:  # pragma: no cover - needs Windows
    """Open *path* as a directory handle without following a reparse point.

    The handle can be used for privacy revalidation and security-descriptor
    reads, so a swap at the path after the open cannot redirect the query. Any
    failure is ``None`` (fail closed).
    """
    try:
        advapi32 = _system_dll("advapi32")
        kernel32 = _system_dll("kernel32")
        _bind_win32(advapi32, kernel32)
        handle = kernel32.CreateFileW(
            str(path),
            _READ_CONTROL,
            _FILE_SHARE_ALL,
            None,
            _OPEN_EXISTING,
            _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
    except Exception:  # noqa: BLE001 - any Win32 failure is a fail-closed verdict
        return None
    return _valid_handle_value(handle)


def close_windows_handle(handle: int) -> None:  # pragma: no cover - needs Windows
    """Close a handle returned by :func:`open_windows_directory_handle`."""
    try:
        kernel32 = _system_dll("kernel32")
        _bind_win32(_system_dll("advapi32"), kernel32)
        kernel32.CloseHandle(ctypes.c_void_p(handle))
    except Exception:  # noqa: BLE001 - a failed close is ignored
        return


def windows_handle_is_private(handle: int, *, require_owner: bool = True) -> bool:  # pragma: no cover
    """Whether an open directory handle names a private directory."""
    try:
        owner_sid, user_sid, entries = _windows_privacy_state(handle=handle)
    except Exception:  # noqa: BLE001 - any Win32 failure is a fail-closed verdict
        return False
    if require_owner:
        return acl_is_private(owner_sid, entries, user_sid)
    return _acl_blocks_foreign_replace(entries, user_sid)


def _windows_privacy_state(  # pragma: no cover - needs Windows
    path: Path | None = None,
    *,
    handle: int | None = None,
) -> tuple[str | None, str | None, tuple[AccessControlEntry, ...] | None]:
    """Read the owner SID, token SID, and DACL entries for a path or open handle.

    The directory is opened with ``CreateFileW`` and
    ``FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT`` and its
    security descriptor is queried through ``GetSecurityInfo`` on that handle,
    so the owner/DACL read cannot be redirected to another target between the
    reparse-point check and the descriptor read. Every Win32 failure (missing
    DLL, binding error, failed call, unreadable ACE) yields the fail-closed
    tuple.
    """
    try:
        advapi32 = _system_dll("advapi32")
        kernel32 = _system_dll("kernel32")
        _bind_win32(advapi32, kernel32)
        user_sid = _current_user_sid(advapi32, kernel32)
        owned_handle: int | None = None
        if handle is None:
            if path is None:
                return None, user_sid, None
            opened = kernel32.CreateFileW(
                str(path),
                _READ_CONTROL,
                _FILE_SHARE_ALL,
                None,
                _OPEN_EXISTING,
                _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,
                None,
            )
            owned_handle = _valid_handle_value(opened)
            if owned_handle is None:
                return None, user_sid, None
            handle = owned_handle
        owner = ctypes.c_void_p()
        dacl = ctypes.c_void_p()
        descriptor = ctypes.c_void_p()
        try:
            result = advapi32.GetSecurityInfo(
                ctypes.c_void_p(handle),
                _SE_FILE_OBJECT,
                _OWNER_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION,
                ctypes.byref(owner),
                None,
                ctypes.byref(dacl),
                None,
                ctypes.byref(descriptor),
            )
            if result != _ERROR_SUCCESS or not descriptor:
                return None, user_sid, None
            try:
                owner_sid = _sid_to_string(advapi32, kernel32, owner)
                entries = _access_control_entries(advapi32, kernel32, dacl) if dacl else None
                return owner_sid, user_sid, entries
            finally:
                kernel32.LocalFree(descriptor)
        finally:
            if owned_handle is not None:
                kernel32.CloseHandle(ctypes.c_void_p(owned_handle))
    except Exception:  # noqa: BLE001 - any Win32 failure is a fail-closed verdict
        return None, None, None


def _bind_win32(advapi32: _Win32Library, kernel32: _Win32Library) -> None:  # pragma: no cover - needs Windows
    """Declare the prototypes every Win32 call in this module relies on.

    Without ``restype``, ctypes truncates a 64-bit ``HANDLE`` or pointer to a C
    ``int``. ``GetCurrentProcess`` returns the pseudo-handle ``-1``, so the
    truncated value is no longer that handle and ``OpenProcessToken`` fails,
    which used to disable the cache on every Windows directory. The argument
    types matter for the same reason: an undeclared ``PSID`` or ``PACL`` is
    passed as a 32-bit integer.
    """
    advapi32.GetSecurityInfo.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.GetSecurityInfo.restype = ctypes.c_uint32
    advapi32.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.OpenProcessToken.restype = ctypes.c_int
    advapi32.GetTokenInformation.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    advapi32.GetTokenInformation.restype = ctypes.c_int
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    advapi32.ConvertSidToStringSidW.restype = ctypes.c_int
    advapi32.GetAce.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.GetAce.restype = ctypes.c_int
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p


def _system_dll(name: str) -> _Win32Library:  # pragma: no cover - needs Windows
    """Load one Win32 system library with last-error reporting."""
    # ``WinDLL`` exists only in the Windows typeshed, and this module is
    # imported on every platform.
    if sys.platform == "win32":
        return ctypes.WinDLL(name, use_last_error=True)
    raise OSError("Win32 system libraries are unavailable on this platform")


def _current_user_sid(advapi32: _Win32Library, kernel32: _Win32Library) -> str | None:  # pragma: no cover
    """The string SID of the user this process runs as, or ``None``."""
    token = ctypes.c_void_p()
    if advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)) == 0:
        return None
    try:
        size = ctypes.c_uint32(0)
        advapi32.GetTokenInformation(token, _TOKEN_USER_CLASS, None, 0, ctypes.byref(size))
        if not size.value:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        if (
            advapi32.GetTokenInformation(
                token, _TOKEN_USER_CLASS, ctypes.cast(buffer, ctypes.c_void_p), size, ctypes.byref(size)
            )
            == 0
        ):
            return None
        token_user = ctypes.cast(buffer, ctypes.POINTER(_TokenUser)).contents
        return _sid_to_string(advapi32, kernel32, ctypes.c_void_p(token_user.user.sid))
    finally:
        kernel32.CloseHandle(token)


def _sid_to_string(
    advapi32: _Win32Library, kernel32: _Win32Library, sid: ctypes.c_void_p
) -> str | None:  # pragma: no cover
    """Convert a binary SID to its ``S-1-...`` form, or ``None``."""
    if not sid:
        return None
    text = ctypes.c_wchar_p()
    if advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)) == 0:
        return None
    try:
        return text.value
    finally:
        kernel32.LocalFree(ctypes.cast(text, ctypes.c_void_p))


def _access_control_entries(  # pragma: no cover - needs Windows
    advapi32: _Win32Library, kernel32: _Win32Library, dacl: ctypes.c_void_p
) -> tuple[AccessControlEntry, ...] | None:
    """Read every ACE of *dacl*, or ``None`` when one cannot be read."""
    acl = ctypes.cast(dacl, ctypes.POINTER(_Acl))
    entries: list[AccessControlEntry] = []
    for index in range(acl.contents.ace_count):
        ace = ctypes.c_void_p()
        if advapi32.GetAce(acl, index, ctypes.byref(ace)) == 0:
            return None
        address = ace.value
        if not address:
            return None
        header = ctypes.cast(ace, ctypes.POINTER(_Ace)).contents
        sid = ""
        if header.ace_type in (_ACCESS_ALLOWED_ACE_TYPE, _ACCESS_DENIED_ACE_TYPE):
            sid_pointer = ctypes.c_void_p(address + ctypes.sizeof(_Ace))
            sid = _sid_to_string(advapi32, kernel32, sid_pointer) or ""
            if not sid:
                return None
        entries.append(
            AccessControlEntry(
                sid=sid,
                mask=header.mask,
                flags=header.ace_flags,
                ace_type=header.ace_type,
            )
        )
    return tuple(entries)


class _Ace(ctypes.Structure):  # pragma: no cover - needs Windows
    """The fixed part of an ``ACCESS_ALLOWED_ACE`` / ``ACCESS_DENIED_ACE``.

    Every ACE starts with the four-byte ``ACE_HEADER`` and carries its access
    mask next, so the SID of an allowed or denied ACE begins at
    ``sizeof(_Ace)``. Object ACEs keep their mask in the same place but put a
    pair of GUIDs before the SID, which is why the policy refuses them instead
    of reading a SID from that offset.
    """

    _fields_ = [
        ("ace_type", ctypes.c_ubyte),
        ("ace_flags", ctypes.c_ubyte),
        ("ace_size", ctypes.c_ushort),
        ("mask", ctypes.c_uint32),
    ]


class _Acl(ctypes.Structure):  # pragma: no cover - needs Windows
    """The fixed part of an ``ACL`` structure."""

    _fields_ = [
        ("acl_revision", ctypes.c_ubyte),
        ("sbz1", ctypes.c_ubyte),
        ("acl_size", ctypes.c_ushort),
        ("ace_count", ctypes.c_ushort),
        ("sbz2", ctypes.c_ushort),
    ]


class _SidAndAttributes(ctypes.Structure):  # pragma: no cover - needs Windows
    """One ``SID_AND_ATTRIBUTES`` entry."""

    _fields_ = [
        ("sid", ctypes.c_void_p),
        ("attributes", ctypes.c_uint32),
    ]


class _TokenUser(ctypes.Structure):  # pragma: no cover - needs Windows
    """The ``TOKEN_USER`` payload of a token query."""

    _fields_ = [("user", _SidAndAttributes)]


#: Windows diagnostic hook used by tests; referencing it here keeps the helper
#: visible to static analysis without exporting it as public API.
_DIAGNOSTIC_HOOKS = (
    _windows_privacy_report,
    open_windows_directory_handle,
    close_windows_handle,
    windows_handle_is_private,
)
