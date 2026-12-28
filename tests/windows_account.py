"""Folders of other owners and junctions, and this user without its administrator rights, for tests on Windows.

The numbers are those of ``winnt.h`` in the Windows SDK.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
from contextlib import contextmanager
from typing import TYPE_CHECKING, Final

import pytest

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

ADMINISTRATORS: Final = "S-1-5-32-544"
SYSTEM: Final = "S-1-5-18"
#: The group of all users: whoever acts for it is not known to be this user.
USERS: Final = "S-1-5-32-545"
AUTHENTICATED_USERS: Final = "S-1-5-11"

_TOKEN_DUPLICATE: Final = 0x2
_TOKEN_IMPERSONATE: Final = 0x4
_TOKEN_QUERY: Final = 0x8
_LUA_TOKEN: Final = 0x4


def run_tool(*command: str) -> None:
    subprocess.run(command, capture_output=True, check=True)  # noqa: S603 - paths a test made


def is_elevated() -> bool:
    """Whether this thread has the rights of an administrator now."""
    return sys.platform == "win32" and bool(ctypes.WinDLL("shell32").IsUserAnAdmin())


def need_elevation() -> None:
    """Skip a test that gives a folder another owner, which takes an administrator."""
    if not is_elevated():
        pytest.skip("only an administrator can give a folder another owner")


def set_owner(path: Path, sid: str) -> None:
    run_tool("icacls", str(path), "/setowner", f"*{sid}")


def allow_only(folder: Path, sid: str) -> None:
    """Replace the whole access list of *folder*: *sid* may do everything, and nobody else anything.

    ``icacls /inheritance:r`` is not enough: it removes inherited entries only, and Windows can give a new folder the
    entries of the folder above it as its own.
    """
    run_tool(
        "powershell",
        "-NoProfile",
        "-Command",
        "$ErrorActionPreference = 'Stop'; "
        "$rights = New-Object System.Security.AccessControl.DirectorySecurity; "
        f"$rights.SetSecurityDescriptorSddlForm('D:P(A;OICI;FA;;;{sid})', 'Access'); "
        f"(Get-Item -LiteralPath '{folder}').SetAccessControl($rights)",
    )


def make_junction(path: Path, target: Path) -> None:
    run_tool("cmd", "/c", "mklink", "/J", str(path), str(target))


@contextmanager
def without_elevation() -> Generator[None]:
    """Run this thread as the same user with the token UAC gives a program that was not elevated."""
    if sys.platform != "win32":
        pytest.skip("only Windows has elevation")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    advapi32.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    advapi32.CreateRestrictedToken.argtypes = (
        [ctypes.c_void_p, ctypes.c_uint32]
        + [kind for _ in range(3) for kind in (ctypes.c_uint32, ctypes.c_void_p)]
        + [ctypes.c_void_p]
    )
    advapi32.ImpersonateLoggedOnUser.argtypes = [ctypes.c_void_p]
    full, limited = ctypes.c_void_p(), ctypes.c_void_p()
    access = _TOKEN_DUPLICATE | _TOKEN_IMPERSONATE | _TOKEN_QUERY
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), access, ctypes.byref(full)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not advapi32.CreateRestrictedToken(full, _LUA_TOKEN, 0, None, 0, None, 0, None, ctypes.byref(limited)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not advapi32.ImpersonateLoggedOnUser(limited):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                yield
            finally:
                if not advapi32.RevertToSelf():
                    raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel32.CloseHandle(limited)
    finally:
        kernel32.CloseHandle(full)
