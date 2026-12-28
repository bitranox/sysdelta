r"""What Windows writes into its registry because sysdelta ran.

Two traces are known, both values named after a program that ran:

* The Background Activity Moderator (BAM) stores when a user last ran a program, under the program's device path.
  Measured on Windows 11 with two snapshots over SSH: that value of the Python program was the only difference
  sysdelta caused; no key, value name or value data held the name sysdelta.
* The Program Compatibility Assistant notes a program a user started from the desktop, under its full path, in the
  hive of that user. Measured on Windows 11 with the built ``sysdelta.exe``.
"""

from __future__ import annotations

import re
from pathlib import PureWindowsPath
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Collection

    from .registry import RegistryValueRecord

_BAM_ROOT: Final = "hklm\\system"
_BAM_KEY: Final = re.compile(r"ControlSet[0-9]{3}\\Services\\bam\\State\\UserSettings\\S-[0-9-]+", re.IGNORECASE)
#: The size of every such value on the Windows 11 it was measured on.
_BAM_SIZE: Final = 24
_DEVICE: Final = re.compile(r"\\Device\\HarddiskVolume[0-9]+", re.IGNORECASE)

#: The hives of the users, by root label.
_USER_ROOT: Final = "hku\\"
_ASSISTANT_KEY: Final = (
    r"Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Compatibility Assistant\Store".casefold()
)

#: The type of both values.
_REG_BINARY: Final = 3


def is_own_trace(value: RegistryValueRecord | None, *, root: str, key_path: str, programs: Collection[str]) -> bool:
    r"""Tell whether Windows wrote *value* because one of *programs* ran.

    Args:
        value: The value as one snapshot holds it; None when that snapshot lacks it.
        root: The label of the hive it lies in, such as ``HKLM\SYSTEM``.
        key_path: The path of its key, relative to that hive.
        programs: Full paths of the programs that took the snapshots.

    Returns:
        True for the last run time of one of the programs, and for the note of the Program Compatibility Assistant
        about one. The device path of a last run time names no drive letter, so there a program at the same path
        on another drive counts too.

    Example:
        >>> from sysdelta.domain.registry import RegistryValueRecord
        >>> name = "\\Device\\HarddiskVolume3\\Tools\\python.exe"
        >>> value = RegistryValueRecord(key_no=0, name=name, reg_type=3, size=24, data=None, data_hash=b"")
        >>> key = "ControlSet001\\Services\\bam\\State\\UserSettings\\S-1-5-18"
        >>> is_own_trace(value, root="HKLM\\SYSTEM", key_path=key, programs=["C:\\Tools\\python.exe"])
        True
    """
    if value is None or value.reg_type != _REG_BINARY:
        return False
    hive = root.casefold()
    if hive == _BAM_ROOT:
        return _is_last_run_time(value, key_path, programs)
    return hive.startswith(_USER_ROOT) and _is_assistant_note(value, key_path, programs)


def _is_last_run_time(value: RegistryValueRecord, key_path: str, programs: Collection[str]) -> bool:
    if value.size != _BAM_SIZE or not _BAM_KEY.fullmatch(key_path):
        return False
    device = _DEVICE.match(value.name)
    if device is None:
        return False
    below_volume = value.name[device.end() :].casefold()
    return any(_below_drive(program) == below_volume for program in programs)


def _is_assistant_note(value: RegistryValueRecord, key_path: str, programs: Collection[str]) -> bool:
    if key_path.casefold() != _ASSISTANT_KEY:
        return False
    name = value.name.casefold()
    return any(str(PureWindowsPath(program)).casefold() == name for program in programs)


def _below_drive(program: str) -> str:
    path = PureWindowsPath(program)
    return str(path)[len(path.drive) :].casefold()


__all__ = ["is_own_trace"]
