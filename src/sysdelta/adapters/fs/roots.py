"""Root description: absolute paths, case sensitivity, filesystem type, capabilities, system roots.

Example:
    >>> import os
    >>> absolute_path(os.curdir) == os.getcwd()
    True
"""

from __future__ import annotations

import ctypes
import os
import platform
import re
import socket
import sys
from typing import TYPE_CHECKING, Final, NamedTuple

from ...domain.enums import Capability
from ...domain.paths import absolute_key, default_label
from ...domain.records import RootInfo

if TYPE_CHECKING:
    from collections.abc import Iterable

    from ...domain.enums import SourceKind

#: Path of the mount table of the calling process on Linux.
MOUNTINFO_PATH: Final = "/proc/self/mountinfo"

#: ``GetDriveTypeW`` result of a fixed (local, non-removable) drive.
DRIVE_FIXED: Final = 3

_DRIVE_LETTER_COUNT: Final = 26
# Fields 1 to 6 of a mountinfo line, then the optional fields up to the " - " separator.
_MOUNTINFO_MOUNT_POINT_FIELD: Final = 4
# mountinfo writes space, tab, newline and backslash in a path as a three-digit octal escape.
_OCTAL_ESCAPE_RE: Final = re.compile(r"\\([0-7]{3})")
_FS_TYPE_SEPARATOR: Final = " - "


class _Mount(NamedTuple):
    """One line of the mount table: where it is mounted and the filesystem type."""

    point: str
    fs_type: str


def absolute_path(path: str) -> str:
    """Return *path* made absolute, with ``.`` and ``..`` collapsed textually.

    No symlink is followed, so ``link/..`` is the directory holding ``link``. Every path a
    command receives goes through this one function before it is used, compared or stored.

    Args:
        path: A path as given on the command line or in configuration.

    Returns:
        ``os.path.abspath(path)``.

    Example:
        >>> base = os.path.abspath(os.sep + "opt")
        >>> absolute_path(os.path.join(base, "a", "..", "b")) == os.path.join(base, "b")
        True
    """
    return os.path.abspath(path)


def is_inside_root(path: str, root: RootInfo) -> bool:
    """Tell whether the real location of *path* lies inside the real location of *root*.

    Both are resolved with :func:`os.path.realpath`, so an output spelled through a symlink
    into the root is inside it, and one spelled through a symlink inside the root that leads
    out of it is not. The comparison is by whole path components, with the root's case
    sensitivity; every path lies inside a filesystem root.

    Args:
        path: An absolute path; it need not exist yet.
        root: The root to test against.

    Returns:
        True when the resolved *path* lies below the resolved root.

    Example:
        >>> from sysdelta.domain.enums import SourceKind
        >>> anchor = os.path.abspath(os.sep)
        >>> root = describe_root(anchor, label=None, source_kind=SourceKind.PATH, ignore_case=None)
        >>> is_inside_root(os.path.join(anchor, "opt", "x.sdsnap"), root)
        True
    """
    root_key = absolute_key(os.path.realpath(root.os_path), case_insensitive=root.case_insensitive)
    path_key = absolute_key(os.path.realpath(path), case_insensitive=root.case_insensitive)
    return root_key == "/" or path_key.startswith(root_key + "/")


def describe_root(path: str, *, label: str | None, source_kind: SourceKind, ignore_case: bool | None) -> RootInfo:
    """Describe the snapshot root at *path*.

    Args:
        path: The root as given; it is made absolute with :func:`absolute_path`.
        label: The root's label, or None for :func:`~sysdelta.domain.paths.default_label`.
        source_kind: Where the root's entries are read from.
        ignore_case: Whether the root's names compare without case; None takes the platform
            default (True on Windows and macOS, else False).

    Returns:
        The root's description. ``fs_type`` is known on Linux only; ``capabilities`` lists the
        metadata fields the root can provide on this operating system.

    Example:
        >>> from sysdelta.domain.enums import SourceKind
        >>> info = describe_root(os.curdir, label="here", source_kind=SourceKind.PATH, ignore_case=True)
        >>> info.label, info.case_insensitive
        ('here', True)
    """
    os_path = absolute_path(path)
    case_insensitive = _platform_ignores_case() if ignore_case is None else ignore_case
    return RootInfo(
        label=label if label is not None else default_label(os_path, case_insensitive=case_insensitive),
        source_kind=source_kind,
        os_path=os_path,
        fs_type=_filesystem_type(os_path),
        case_insensitive=case_insensitive,
        capabilities=_capabilities(os_path),
    )


def list_system_roots() -> list[str]:
    r"""Return the roots a whole-system snapshot covers.

    Returns:
        ``["/"]`` on POSIX. On Windows the root (``"C:\\"``) of every fixed drive, in
        drive-letter order.

    Example:
        >>> roots = list_system_roots()
        >>> all(os.path.isabs(root) for root in roots)
        True
    """
    if sys.platform != "win32":
        return ["/"]
    kernel32 = ctypes.windll.kernel32
    kernel32.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
    kernel32.GetDriveTypeW.restype = ctypes.c_uint
    kernel32.GetLogicalDrives.restype = ctypes.c_uint32
    mask = int(kernel32.GetLogicalDrives())
    roots: list[str] = []
    for index in range(_DRIVE_LETTER_COUNT):
        if not mask & (1 << index):
            continue
        root = chr(ord("A") + index) + ":\\"
        if int(kernel32.GetDriveTypeW(root)) == DRIVE_FIXED:
            roots.append(root)
    return roots


def host_facts() -> tuple[str, str, str]:
    """Return what a snapshot records about the machine taking it.

    Returns:
        ``(host name, sys.platform, platform.platform())``.

    Example:
        >>> host_facts()[1] == sys.platform
        True
    """
    return (socket.gethostname(), sys.platform, platform.platform())


def _platform_ignores_case() -> bool:
    return sys.platform in {"win32", "darwin"}


def _capabilities(os_path: str) -> frozenset[Capability]:
    found = {Capability.FILE_ID, Capability.NLINK}
    if sys.platform == "win32":
        found.add(Capability.WIN_ATTRIBUTES)
    else:
        found.update((Capability.MODE, Capability.OWNER, Capability.CTIME))
    if sys.platform == "linux":
        found.add(Capability.ACL)
    if _has_birth_time(os_path):
        found.add(Capability.BIRTH_TIME)
    return frozenset(found)


def _has_birth_time(os_path: str) -> bool:
    try:
        result = os.stat(os_path)
    except OSError:
        return False
    return hasattr(result, "st_birthtime_ns")


def _filesystem_type(os_path: str) -> str | None:
    """The type of the filesystem holding *os_path* on Linux; None on any failure or other OS."""
    if sys.platform != "linux":
        return None
    try:
        with open(MOUNTINFO_PATH, encoding="utf-8", errors="surrogateescape") as mountinfo:
            return _longest_mount_type(mountinfo, os_path)
    except OSError:
        return None


def _longest_mount_type(lines: Iterable[str], os_path: str) -> str | None:
    """The filesystem type of the longest mount point in *lines* that is a path prefix of *os_path*.

    Among mount points of equal length the last line wins: a later line with the same mount
    point is mounted over the earlier one, so it is the filesystem the path actually reaches.

    Example:
        >>> table = ["22 1 0:21 / / rw - ext4 /dev/sda1 rw", "30 22 0:25 / /tmp rw shared:5 - tmpfs tmpfs rw"]
        >>> _longest_mount_type(table, "/tmp/a"), _longest_mount_type(table, "/tmpx"), _longest_mount_type([], "/")
        ('tmpfs', 'ext4', None)
        >>> _longest_mount_type([*table, "31 30 0:26 / /tmp rw - cgroup2 cgroup2 rw"], "/tmp/a")
        'cgroup2'
    """
    best_length = -1
    best_type: str | None = None
    for line in lines:
        mount = _parse_mount(line)
        if mount is None:
            continue
        if len(mount.point) >= best_length and _is_path_prefix(mount.point, os_path):
            best_length, best_type = len(mount.point), mount.fs_type
    return best_type


def _parse_mount(line: str) -> _Mount | None:
    head, separator, tail = line.partition(_FS_TYPE_SEPARATOR)
    fields = head.split(" ")
    tail_fields = tail.split(" ")
    if not separator or len(fields) <= _MOUNTINFO_MOUNT_POINT_FIELD or not tail_fields[0]:
        return None
    mount_point = _OCTAL_ESCAPE_RE.sub(lambda match: chr(int(match.group(1), 8)), fields[_MOUNTINFO_MOUNT_POINT_FIELD])
    return _Mount(point=mount_point, fs_type=tail_fields[0])


def _is_path_prefix(mount_point: str, os_path: str) -> bool:
    if mount_point == "/":
        return os_path.startswith("/")
    return os_path == mount_point or os_path.startswith(mount_point + "/")


__all__ = [
    "DRIVE_FIXED",
    "MOUNTINFO_PATH",
    "absolute_path",
    "describe_root",
    "host_facts",
    "is_inside_root",
    "list_system_roots",
]
