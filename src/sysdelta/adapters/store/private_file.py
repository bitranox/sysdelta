"""Files and folders on Windows that only their user, administrators and the system can open.

The mode of ``os.open`` says nothing about readers there: a new file takes the rights of its folder,
and in a folder such as ``C:\\temp`` every local user can read it.
"""

from __future__ import annotations

import ctypes
import os
import sys
from contextlib import contextmanager
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

_TOKEN_QUERY: Final = 0x8
_TOKEN_USER: Final = 1
_SDDL_REVISION_1: Final = 1
_GENERIC_WRITE: Final = 0x40000000
_CREATE_NEW: Final = 1
_FILE_ATTRIBUTE_NORMAL: Final = 0x80
_INVALID_HANDLE: Final = ctypes.c_void_p(-1).value
#: Protected, so nothing is inherited: full access for the system, administrators and the owner, and for
#: the user by name, because administrators as a group own what an elevated process creates.
_RIGHTS: Final = "D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FA;;;OW)(A;;FA;;;{user})"
#: The same for a folder, passed on to what is created in it.
_FOLDER_RIGHTS: Final = "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;OW)(A;OICI;FA;;;{user})"
#: DACL_SECURITY_INFORMATION and PROTECTED_DACL_SECURITY_INFORMATION: replace the list, inherit nothing.
_PROTECTED_ACCESS_LIST: Final = 0x4 | 0x80000000
_OWNER_SECURITY_INFORMATION: Final = 0x1
#: SE_FILE_OBJECT of SE_OBJECT_TYPE: the handle is one of a file or folder.
_FILE_OBJECT: Final = 1
#: READ_CONTROL, WRITE_DAC and FILE_READ_ATTRIBUTES: read the owner, set the access list, read the kind.
_CHECK_AND_CLOSE: Final = 0x20000 | 0x40000 | 0x80
#: FILE_SHARE_READ, FILE_SHARE_WRITE and FILE_SHARE_DELETE: another run may be using the folder.
_SHARE_ALL: Final = 0x1 | 0x2 | 0x4
_OPEN_EXISTING: Final = 3
#: FILE_FLAG_BACKUP_SEMANTICS, without which no folder opens, and FILE_FLAG_OPEN_REPARSE_POINT, which
#: opens a link itself instead of what it leads to.
_FOLDER_ITSELF: Final = 0x02000000 | 0x00200000
#: FileAttributeTagInfo of FILE_INFO_BY_HANDLE_CLASS.
_ATTRIBUTE_TAG_INFO: Final = 9
#: SYSTEM and the administrators, who can open everything anyway. Administrators as a group own what an
#: elevated run of the same user made.
_TRUSTED_OWNERS: Final = frozenset({"S-1-5-18", "S-1-5-32-544"})


class _SecurityAttributes(ctypes.Structure):
    """``SECURITY_ATTRIBUTES``; fixed-width types, so its layout is the same everywhere."""

    _fields_ = (
        ("length", ctypes.c_uint32),
        ("descriptor", ctypes.c_void_p),
        ("inherit_handle", ctypes.c_int32),
    )


class _AttributeTagInfo(ctypes.Structure):
    """``FILE_ATTRIBUTE_TAG_INFO``."""

    _fields_ = (("attributes", ctypes.c_uint32), ("reparse_tag", ctypes.c_uint32))


def _current_user_sid() -> str:
    """The SID of the user this process runs as, from its token."""
    if sys.platform != "win32":
        msg = "only Windows has user SIDs"
        raise OSError(msg)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    advapi32.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.GetTokenInformation.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    token = ctypes.c_void_p()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = ctypes.c_uint32()
        # The first call only tells the size.
        advapi32.GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(size))
        user = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token, _TOKEN_USER, user, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.CloseHandle(token)
    # TOKEN_USER begins with the pointer to the SID, which lies in the same buffer.
    return _sid_text(ctypes.c_void_p.from_buffer(user))


def _sid_text(sid: ctypes.c_void_p) -> str:
    """The SID at *sid* as text."""
    if sys.platform != "win32":
        msg = "only Windows has SIDs"
        raise OSError(msg)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    text = ctypes.c_void_p()
    if not advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.wstring_at(text)
    finally:
        kernel32.LocalFree(text)


@contextmanager
def _descriptor(template: str) -> Generator[ctypes.c_void_p]:
    """The security descriptor of the rights *template*, with the user of this process as ``{user}``."""
    rights = template.format(user=_current_user_sid())
    if sys.platform != "win32":
        msg = "only Windows has security descriptors"
        raise OSError(msg)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
    ]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    descriptor = ctypes.c_void_p()
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        rights, _SDDL_REVISION_1, ctypes.byref(descriptor), None
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield descriptor
    finally:
        kernel32.LocalFree(descriptor)


def create_private_file(path: Path) -> None:
    """Create the empty file *path*, private from its first moment; fail if anything is already there.

    A file system without access lists (FAT, exFAT) takes the file and ignores the rights.

    Args:
        path: Absolute path of the new file.

    Raises:
        FileExistsError: An entry has that name.
        OSError: The file cannot be created, or this is not Windows.
    """
    with _descriptor(_RIGHTS) as descriptor:
        if sys.platform != "win32":
            return
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.POINTER(_SecurityAttributes),
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        kernel32.CreateFileW.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        attributes = _SecurityAttributes(
            length=ctypes.sizeof(_SecurityAttributes), descriptor=descriptor, inherit_handle=0
        )
        handle = kernel32.CreateFileW(
            os.fspath(path), _GENERIC_WRITE, 0, ctypes.byref(attributes), _CREATE_NEW, _FILE_ATTRIBUTE_NORMAL, None
        )
        if handle == _INVALID_HANDLE:
            # WinError picks the class by the code: ERROR_FILE_EXISTS becomes FileExistsError.
            raise ctypes.WinError(ctypes.get_last_error())
        kernel32.CloseHandle(handle)


@contextmanager
def open_folder(path: Path) -> Generator[int]:
    """Open *path* itself, a link included, so that what is checked and what is changed are one entry.

    Args:
        path: Absolute path of an existing entry.

    Yields:
        The handle, for the other functions here; closed when the block ends.

    Raises:
        OSError: This user may not open it so, or this is not Windows.
    """
    if sys.platform != "win32":
        msg = "only Windows opens folders this way"
        raise OSError(msg)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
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
    handle = kernel32.CreateFileW(
        os.fspath(path), _CHECK_AND_CLOSE, _SHARE_ALL, None, _OPEN_EXISTING, _FOLDER_ITSELF, None
    )
    if handle == _INVALID_HANDLE:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield handle
    finally:
        kernel32.CloseHandle(handle)


def attributes_of(opened: int) -> int:
    """Return the ``FILE_ATTRIBUTE_*`` bits of the entry behind the handle *opened*.

    Raises:
        OSError: They cannot be read, or this is not Windows.
    """
    if sys.platform != "win32":
        msg = "only Windows has file attributes"
        raise OSError(msg)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetFileInformationByHandleEx.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int32,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    info = _AttributeTagInfo()
    if not kernel32.GetFileInformationByHandleEx(opened, _ATTRIBUTE_TAG_INFO, ctypes.byref(info), ctypes.sizeof(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    return info.attributes


def has_trusted_owner(opened: int) -> bool:
    """Whether this user, the administrators or the system own the entry behind the handle *opened*.

    An owner can always change the access list, so nobody else's folder can be made private.

    Raises:
        OSError: The owner cannot be read, or this is not Windows.
    """
    if sys.platform != "win32":
        msg = "only Windows has owners by SID"
        raise OSError(msg)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    advapi32.GetSecurityInfo.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int32,
        ctypes.c_uint32,
        *[ctypes.c_void_p] * 5,
    ]
    advapi32.GetSecurityInfo.restype = ctypes.c_uint32
    # The owner lies in the descriptor, which is this function's to free.
    owner, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
    error = advapi32.GetSecurityInfo(
        opened,
        _FILE_OBJECT,
        _OWNER_SECURITY_INFORMATION,
        ctypes.byref(owner),
        None,
        None,
        None,
        ctypes.byref(descriptor),
    )
    if error:
        raise ctypes.WinError(error)
    try:
        # An entry can have no owner at all.
        return bool(owner) and _sid_text(owner) in _TRUSTED_OWNERS | {_current_user_sid()}
    finally:
        kernel32.LocalFree(descriptor)


def restrict_folder(opened: int) -> None:
    """Close a folder to everybody but its user, administrators and the system.

    Windows passes the rights on to what is in the folder and takes its rights from there.

    Args:
        opened: The handle of the folder, from :func:`open_folder`.

    Raises:
        OSError: Its access list cannot be changed, or this is not Windows.
    """
    with _descriptor(_FOLDER_RIGHTS) as descriptor:
        if sys.platform != "win32":
            return
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi32.GetSecurityDescriptorDacl.argtypes = [ctypes.c_void_p] * 4
        advapi32.SetSecurityInfo.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int32,
            ctypes.c_uint32,
            *[ctypes.c_void_p] * 4,
        ]
        advapi32.SetSecurityInfo.restype = ctypes.c_uint32
        present, access_list, defaulted = ctypes.c_int32(), ctypes.c_void_p(), ctypes.c_int32()
        if not advapi32.GetSecurityDescriptorDacl(
            descriptor, ctypes.byref(present), ctypes.byref(access_list), ctypes.byref(defaulted)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        error = advapi32.SetSecurityInfo(opened, _FILE_OBJECT, _PROTECTED_ACCESS_LIST, None, None, access_list, None)
        if error:
            raise ctypes.WinError(error)


__all__ = ["attributes_of", "create_private_file", "has_trusted_owner", "open_folder", "restrict_folder"]
