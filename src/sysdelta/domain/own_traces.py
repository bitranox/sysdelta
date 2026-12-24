r"""What Windows writes into its registry because sysdelta ran.

One trace is known. The Background Activity Moderator (BAM) stores when a user last ran a program, in a value
whose name is the program's device path. Measured on Windows 11 with two snapshots over SSH: that value of the
Python program was the only difference sysdelta caused; no key, value name or value data held the name sysdelta.
"""

from __future__ import annotations

import re
from pathlib import PureWindowsPath
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Collection

    from .registry import RegistryValueRecord

_BAM_KEY: Final = re.compile(r"ControlSet[0-9]{3}\\Services\\bam\\State\\UserSettings\\S-[0-9-]+", re.IGNORECASE)
#: The type (``REG_BINARY``) and size of every such value on the Windows 11 it was measured on.
_BAM_TYPE: Final = 3
_BAM_SIZE: Final = 24
_DEVICE: Final = re.compile(r"\\Device\\HarddiskVolume[0-9]+", re.IGNORECASE)


def is_own_trace(value: RegistryValueRecord | None, *, key_path: str, programs: Collection[str]) -> bool:
    r"""Tell whether Windows wrote *value* because one of *programs* ran.

    Args:
        value: The value in the later snapshot; None when it is gone, which running a program never causes.
        key_path: The path of its key, relative to the ``SYSTEM`` hive.
        programs: Full paths of the programs that took the snapshots.

    Returns:
        True for the last run time of one of the programs. The device path names no drive letter, so a program
        at the same path on another drive counts too.

    Example:
        >>> from sysdelta.domain.registry import RegistryValueRecord
        >>> name = "\\Device\\HarddiskVolume3\\Tools\\python.exe"
        >>> value = RegistryValueRecord(key_no=0, name=name, reg_type=3, size=24, data=None, data_hash=b"")
        >>> key = "ControlSet001\\Services\\bam\\State\\UserSettings\\S-1-5-18"
        >>> is_own_trace(value, key_path=key, programs=["C:\\Tools\\python.exe"])
        True
    """
    if value is None or not programs or not _BAM_KEY.fullmatch(key_path):
        return False
    if (value.reg_type, value.size) != (_BAM_TYPE, _BAM_SIZE):
        return False
    device = _DEVICE.match(value.name)
    if device is None:
        return False
    below_volume = value.name[device.end() :].casefold()
    return any(_below_drive(program) == below_volume for program in programs)


def _below_drive(program: str) -> str:
    path = PureWindowsPath(program)
    return str(path)[len(path.drive) :].casefold()


__all__ = ["is_own_trace"]
