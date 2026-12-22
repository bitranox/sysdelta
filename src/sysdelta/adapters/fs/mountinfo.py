"""The Linux mount table: one :class:`Mount` per line of ``/proc/self/mountinfo``.

Both the root description (the filesystem type of a root) and the walker (which mounts are
pseudo filesystems) read the table through :func:`parse_mount`, so the two agree on what a line
says.

Example:
    >>> mount = parse_mount("30 22 0:25 / /tmp rw shared:5 - tmpfs tmpfs rw")
    >>> mount.point, mount.fs_type
    ('/tmp', 'tmpfs')
    >>> parse_mount("not a mount line") is None
    True
"""

from __future__ import annotations

import os
import re
import sys
from typing import TYPE_CHECKING, Final, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Iterable

#: Path of the mount table of the calling process on Linux.
MOUNTINFO_PATH: Final = "/proc/self/mountinfo"

# Fields 1 to 6 of a mountinfo line, then the optional fields up to the " - " separator.
_DEVICE_FIELD: Final = 2
_MOUNT_POINT_FIELD: Final = 4
# mountinfo writes space, tab, newline and backslash in a path as a three-digit octal escape.
_OCTAL_ESCAPE_RE: Final = re.compile(r"\\([0-7]{3})")
_DEVICE_RE: Final = re.compile(r"([0-9]+):([0-9]+)")
_FS_TYPE_SEPARATOR: Final = " - "


class Mount(NamedTuple):
    """One line of the mount table.

    Attributes:
        point: Where it is mounted, escapes decoded.
        fs_type: The filesystem type.
        device: The ``st_dev`` of the paths on it, from the line's ``major:minor`` field; None
            when the field is malformed or the platform has no ``os.makedev``.
    """

    point: str
    fs_type: str
    device: int | None


def read_mount_table() -> tuple[str, ...]:
    """Return the lines of the calling process's mount table; none off Linux or when unreadable.

    Example:
        >>> isinstance(read_mount_table(), tuple)
        True
    """
    if sys.platform != "linux":
        return ()
    try:
        with open(MOUNTINFO_PATH, encoding="utf-8", errors="surrogateescape") as mountinfo:
            return tuple(mountinfo)
    except OSError:
        return ()


def parse_mount(line: str) -> Mount | None:
    """Parse one mountinfo *line*; None when it has no ``" - "`` separator or too few fields.

    Example:
        >>> parse_mount(r"40 1 0:5 / /opt/a\\040b rw - proc proc rw").point
        '/opt/a b'
    """
    head, separator, tail = line.partition(_FS_TYPE_SEPARATOR)
    fields = head.split(" ")
    tail_fields = tail.split(" ")
    if not separator or len(fields) <= _MOUNT_POINT_FIELD or not tail_fields[0]:
        return None
    point = _OCTAL_ESCAPE_RE.sub(lambda match: chr(int(match.group(1), 8)), fields[_MOUNT_POINT_FIELD])
    return Mount(point=point, fs_type=tail_fields[0], device=_device(fields[_DEVICE_FIELD]))


def devices_of_types(lines: Iterable[str], fs_types: frozenset[str]) -> frozenset[int]:
    """The devices of every mount in *lines* whose type is in *fs_types*.

    Example:
        >>> import os
        >>> table = ["1 0 8:1 / / rw - ext4 /dev/sda1 rw", "2 1 0:21 / /proc rw - proc proc rw"]
        >>> devices_of_types(table, frozenset({"proc"})) == ({os.makedev(0, 21)} if hasattr(os, "makedev") else set())
        True
    """
    found: set[int] = set()
    for line in lines:
        mount = parse_mount(line)
        if mount is not None and mount.device is not None and mount.fs_type in fs_types:
            found.add(mount.device)
    return frozenset(found)


def _device(field: str) -> int | None:
    match = _DEVICE_RE.fullmatch(field)
    if match is None or sys.platform == "win32":
        return None
    return os.makedev(int(match.group(1)), int(match.group(2)))


__all__ = [
    "MOUNTINFO_PATH",
    "Mount",
    "devices_of_types",
    "parse_mount",
    "read_mount_table",
]
