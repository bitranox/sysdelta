"""Copies of the two hives Windows denies reading live: SAM and SECURITY."""

from __future__ import annotations

import ctypes
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Final

from ...domain.errors import RegistrySourceError

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

PROTECTED_HIVES: Final = ("SAM", "SECURITY")

_BACKUP_PRIVILEGE: Final = "SeBackupPrivilege"
_TOKEN_ADJUST_PRIVILEGES: Final = 0x20
_TOKEN_QUERY: Final = 0x8
_SE_PRIVILEGE_ENABLED: Final = 0x2
#: Opens a key by the backup privilege instead of its access rights.
_REG_OPTION_BACKUP_RESTORE: Final = 0x4


class _TokenPrivilege(ctypes.Structure):
    """``TOKEN_PRIVILEGES`` with one entry; fixed-width types, so its layout is the same everywhere."""

    _fields_ = (
        ("count", ctypes.c_uint32),
        ("luid_low", ctypes.c_uint32),
        ("luid_high", ctypes.c_int32),
        ("attributes", ctypes.c_uint32),
    )


def _enable_backup_privilege() -> None:
    """Switch on the right to save any key; an administrator holds it switched off.

    Raises:
        PermissionError: The process does not hold it, because it does not run as administrator.
    """
    if sys.platform != "win32":
        msg = "only Windows has this privilege"
        raise PermissionError(msg)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    advapi32.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.LookupPrivilegeValueW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_void_p]
    advapi32.AdjustTokenPrivileges.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int32,
        ctypes.POINTER(_TokenPrivilege),
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    token = ctypes.c_void_p()
    access = _TOKEN_ADJUST_PRIVILEGES | _TOKEN_QUERY
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), access, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        wanted = _TokenPrivilege(count=1, attributes=_SE_PRIVILEGE_ENABLED)
        luid = ctypes.byref(wanted, _TokenPrivilege.luid_low.offset)
        if not advapi32.LookupPrivilegeValueW(None, _BACKUP_PRIVILEGE, luid):
            raise ctypes.WinError(ctypes.get_last_error())
        advapi32.AdjustTokenPrivileges(token, 0, ctypes.byref(wanted), 0, None, None)
        # The call succeeds without granting anything; only the error code tells.
        if ctypes.get_last_error() != 0:
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.CloseHandle(token)


def _save(name: str, target: Path) -> None:
    """Save the hive ``HKLM\\name`` to the new file *target*."""
    if sys.platform != "win32":
        msg = "only Windows can save its registry"
        raise PermissionError(msg)
    import winreg  # noqa: PLC0415 - exists on Windows only

    with winreg.OpenKeyEx(winreg.HKEY_LOCAL_MACHINE, name, _REG_OPTION_BACKUP_RESTORE, winreg.KEY_READ) as key:
        winreg.SaveKey(key, str(target))


@contextmanager
def saved_protected_hives() -> Generator[Mapping[str, Path]]:
    """Save SAM and SECURITY to a folder only this user can read, and delete it afterwards.

    Yields:
        The copy of each hive, by its name.

    Raises:
        RegistrySourceError: Windows refuses it, most often because the process is not elevated.
    """
    folder = Path(tempfile.mkdtemp(prefix="sysdelta-hives-"))
    try:
        copies = {name: folder / name for name in PROTECTED_HIVES}
        try:
            _enable_backup_privilege()
            for name, target in copies.items():
                _save(name, target)
        except OSError as exc:
            msg = f"cannot save the protected hives (run as administrator): {exc}"
            raise RegistrySourceError(msg) from exc
        yield copies
    finally:
        shutil.rmtree(folder)


__all__ = ["PROTECTED_HIVES", "saved_protected_hives"]
