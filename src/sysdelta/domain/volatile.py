"""Volatile-path rule and the default exclude patterns.

All patterns are lower case with ``/`` separators and are compared against a case-folded
relative path, so one rule serves every operating system.

Example:
    >>> is_volatile("home/u/.cache/x", root_is_fs_root=True)
    True
    >>> is_volatile("tmp/x", root_is_fs_root=False)
    False
"""

from __future__ import annotations

from typing import Final

#: Applied to every root, anchored at the root.
DEFAULT_EXCLUDE_PATTERNS: Final = ("/pagefile.sys", "/hiberfil.sys", "/swapfile.sys", "/swapfile")

#: Applied only to a root whose ``os_path`` is exactly ``"/"``.
PSEUDO_FS_PATTERNS: Final = ("/proc/", "/sys/", "/dev/", "/run/")

#: Linux filesystem types the walker records as a row but never descends into, below any root.
#: They are the types the kernel and systemd mount at and below the ``PSEUDO_FS_PATTERNS``
#: directories: ``/proc`` (proc, binfmt_misc), ``/sys`` (sysfs, cgroup, cgroup2, securityfs,
#: debugfs, tracefs, pstore, efivarfs, bpf, configfs, fusectl, selinuxfs), ``/dev`` (devtmpfs,
#: devpts, mqueue, hugetlbfs) and ``/run`` (nsfs, rpc_pipefs). ``tmpfs``, the type of ``/run``
#: itself, is left out: ``/tmp`` and ``/dev/shm`` hold real files on it.
PSEUDO_FS_TYPES: Final = frozenset(
    {
        "binfmt_misc",
        "bpf",
        "cgroup",
        "cgroup2",
        "configfs",
        "debugfs",
        "devpts",
        "devtmpfs",
        "efivarfs",
        "fusectl",
        "hugetlbfs",
        "mqueue",
        "nsfs",
        "proc",
        "pstore",
        "rpc_pipefs",
        "securityfs",
        "selinuxfs",
        "sysfs",
        "tracefs",
    }
)

#: Volatile only under a filesystem root, so a root chosen inside a temp area is not hidden.
# ruff S108 and bandit B108 read these as temp-file paths; they are patterns compared with
# stored relative paths and are never opened.
VOLATILE_ROOT_PREFIXES: Final = ("/tmp/", "/var/tmp/", "/var/cache/", "/windows/temp/")  # noqa: S108  # nosec B108

#: Volatile anywhere in a path. The last four are the cache directories of Chromium-based
#: browsers and of Firefox inside a profile.
VOLATILE_MARKERS: Final = (
    "/.cache/",
    "/appdata/local/temp/",
    "/appdata/local/microsoft/windows/inetcache/",
    "/library/caches/",
    "/cache/cache_data/",
    "/code cache/",
    "/gpucache/",
    "/cache2/",
)


def is_volatile(rel_path: str, *, root_is_fs_root: bool) -> bool:
    """Tell whether a relative path lies in an area that changes constantly.

    Args:
        rel_path: The entry's relative path with ``/`` separators, ``"."`` for the root.
        root_is_fs_root: Whether the snapshot root is a whole filesystem (``/`` or a drive).

    Returns:
        True when the path, or the directory it names, is a cache or temp area.

    Example:
        >>> is_volatile("tmp", root_is_fs_root=True)
        True
        >>> is_volatile("tmpfiles/x", root_is_fs_root=True)
        False
    """
    if rel_path == ".":
        return False
    # Wrapping in "/" lets a marker match the directory itself and never a name prefix.
    padded = "/" + rel_path.casefold() + "/"
    if any(marker in padded for marker in VOLATILE_MARKERS):
        return True
    return root_is_fs_root and padded.startswith(VOLATILE_ROOT_PREFIXES)


__all__ = [
    "DEFAULT_EXCLUDE_PATTERNS",
    "PSEUDO_FS_PATTERNS",
    "PSEUDO_FS_TYPES",
    "VOLATILE_MARKERS",
    "VOLATILE_ROOT_PREFIXES",
    "is_volatile",
]
