"""Volatile-path rule and the pinned default exclude patterns."""

from __future__ import annotations

import pytest

from sysdelta.domain.volatile import (
    DEFAULT_EXCLUDE_PATTERNS,
    PSEUDO_FS_PATTERNS,
    VOLATILE_MARKERS,
    VOLATILE_ROOT_PREFIXES,
    is_volatile,
)


@pytest.mark.os_agnostic
def test_pinned_pattern_tuples() -> None:
    assert DEFAULT_EXCLUDE_PATTERNS == ("/pagefile.sys", "/hiberfil.sys", "/swapfile.sys", "/swapfile")
    assert PSEUDO_FS_PATTERNS == ("/proc/", "/sys/", "/dev/", "/run/")
    assert VOLATILE_ROOT_PREFIXES == ("/tmp/", "/var/tmp/", "/var/cache/", "/windows/temp/")
    assert VOLATILE_MARKERS == (
        "/.cache/",
        "/appdata/local/temp/",
        "/appdata/local/microsoft/windows/inetcache/",
        "/library/caches/",
        "/cache/cache_data/",
        "/code cache/",
        "/gpucache/",
        "/cache2/",
    )


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("rel_path", "root_is_fs_root", "expected"),
    [
        ("tmp/x", True, True),
        ("tmp/x", False, False),
        ("Users/x/AppData/Local/Temp/a.bin", False, True),
        ("home/u/.cache/x", True, True),
        (".", True, False),
        ("tmpfiles/x", True, False),
        ("tmp", True, True),
        ("Users/x/AppData/Local/Google/Chrome/User Data/Default/Cache/Cache_Data/f_0001", False, True),
        ("p/cache2/entries/AB12", False, True),
        ("src/cache/data.py", False, False),
        ("Windows/Temp/x.log", True, True),
        ("var/cache/apt/a.deb", True, True),
        ("var/cache/apt/a.deb", False, False),
        (".cache/x", False, True),
    ],
)
def test_is_volatile(rel_path: str, root_is_fs_root: bool, expected: bool) -> None:
    assert is_volatile(rel_path, root_is_fs_root=root_is_fs_root) is expected
