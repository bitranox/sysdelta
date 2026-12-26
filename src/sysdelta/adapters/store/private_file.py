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


class _SecurityAttributes(ctypes.Structure):
    """``SECURITY_ATTRIBUTES``; fixed-width types, so its layout is the same everywhere."""

    _fields_ = (
        ("length", ctypes.c_uint32),
        ("descriptor", ctypes.c_void_p),
        ("inherit_handle", ctypes.c_int32),
    )


def _current_user_sid() -> str:
    """The SID of the user this process runs as, from its token."""
    if sys.platform != "win32":
        msg = "only Windows has user SIDs"
        raise OSError(msg)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    advapi32.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.GetTokenInformation.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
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
    sid = ctypes.c_void_p.from_buffer(user)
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


def restrict_folder(path: Path) -> None:
    """Close the folder *path* to everybody but its user, administrators and the system.

    Args:
        path: Absolute path of the folder, which must not be a link.

    Raises:
        OSError: Its access list cannot be changed, or this is not Windows.
    """
    with _descriptor(_FOLDER_RIGHTS) as descriptor:
        if sys.platform != "win32":
            return
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi32.SetFileSecurityW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_void_p]
        if not advapi32.SetFileSecurityW(os.fspath(path), _PROTECTED_ACCESS_LIST, descriptor):
            raise ctypes.WinError(ctypes.get_last_error())


__all__ = ["create_private_file", "restrict_folder"]
