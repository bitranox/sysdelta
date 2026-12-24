r"""What the columns of a listing hold for one registry key or value.

Example:
    >>> from sysdelta.domain.registry import RegistryValueRecord
    >>> from sysdelta.domain.registry_changes import RegistryRow
    >>> value = RegistryValueRecord(key_no=1, name="Start", reg_type=4, size=4, data=b"\2\0\0\0", data_hash=b"\1")
    >>> cells = registry_cells(RegistryRow(path="Services\\Tcpip", record=value))
    >>> cells.value_name, cells.value_type, cells.data, cells.data_hash
    ('Start', 'REG_DWORD', '2', '01')
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ...domain.enums import RegistryEntryKind
from ...domain.registry import RegistryValueRecord, data_text, filetime_ns, type_name

if TYPE_CHECKING:
    from ...domain.registry_changes import RegistryRow


@dataclass(frozen=True, slots=True, kw_only=True)
class RegistryCells:
    """The cells of one key or value; a cell that does not apply is None.

    Attributes:
        kind: Whether it is a key or a value.
        size: The number of data bytes of a value.
        mtime_ns: The last write of a key.
        data_hash: The SHA-256 of a value's data, in hex.
        error: Why a key could not be read whole.
        value_name: The name of a value, ``""`` for the default value.
        value_type: The type of a value.
        data: The data of a value in readable form; None too when it was too large to keep.
    """

    kind: RegistryEntryKind
    size: int | None = None
    mtime_ns: int | None = None
    data_hash: str | None = None
    error: str | None = None
    value_name: str | None = None
    value_type: str | None = None
    data: str | None = None


def registry_cells(row: RegistryRow) -> RegistryCells:
    """Return the cells of *row*."""
    record = row.record
    if isinstance(record, RegistryValueRecord):
        return RegistryCells(
            kind=RegistryEntryKind.VALUE,
            size=record.size,
            data_hash=record.data_hash.hex(),
            value_name=record.name,
            value_type=type_name(record.reg_type),
            data=data_text(record.reg_type, record.data),
        )
    return RegistryCells(
        kind=RegistryEntryKind.KEY,
        mtime_ns=None if record.last_write is None else filetime_ns(record.last_write),
        error=record.error,
    )


def full_key_path(label: str, path: str) -> str:
    r"""Return the full path of the key *path* of the root *label*.

    Example:
        >>> full_key_path("HKLM\\SOFTWARE", "Vendor\\App"), full_key_path("HKLM\\SOFTWARE", "")
        ('HKLM\\SOFTWARE\\Vendor\\App', 'HKLM\\SOFTWARE')
    """
    return f"{label}\\{path}" if path else label


__all__ = ["RegistryCells", "full_key_path", "registry_cells"]
