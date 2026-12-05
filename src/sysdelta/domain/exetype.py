"""Executable format detected from the first bytes of a file.

Example:
    >>> detect_exe_type(b"#!/bin/sh")
    <ExeType.SCRIPT: 'script'>
    >>> detect_exe_type(b"") is None
    True
"""

from __future__ import annotations

from typing import Final

from sysdelta.domain.enums import ExeType

EXE_HEAD_BYTES: Final = 8
FAT_ARCH_MAX: Final = 30

_FAT_COUNT_START: Final = 4

# Magic prefixes in the order they are tried; none is a prefix of another.
_PREFIXES: Final[tuple[tuple[bytes, ExeType], ...]] = (
    (b"MZ", ExeType.PE),
    (b"\x7fELF", ExeType.ELF),
    (bytes.fromhex("feedface"), ExeType.MACHO),
    (bytes.fromhex("feedfacf"), ExeType.MACHO),
    (bytes.fromhex("cefaedfe"), ExeType.MACHO),
    (bytes.fromhex("cffaedfe"), ExeType.MACHO),
    (b"#!", ExeType.SCRIPT),
)

# A fat Mach-O and a Java class file share these magics; the next four bytes tell them apart.
_FAT_MAGICS: Final = (bytes.fromhex("cafebabe"), bytes.fromhex("cafebabf"))


def _is_fat_macho(head: bytes) -> bool:
    """Tell a fat Mach-O header from a Java class file sharing its magic.

    A fat binary stores its architecture count (small) at offset 4; a class file stores its
    major version there (45 or more).
    """
    if len(head) < EXE_HEAD_BYTES or head[:_FAT_COUNT_START] not in _FAT_MAGICS:
        return False
    count = int.from_bytes(head[_FAT_COUNT_START:EXE_HEAD_BYTES], "big")
    return 1 <= count <= FAT_ARCH_MAX


def detect_exe_type(head: bytes) -> ExeType | None:
    """Return the executable format named by a file's first bytes.

    Args:
        head: The first :data:`EXE_HEAD_BYTES` bytes of the file (fewer for a short file).

    Returns:
        The detected :class:`ExeType`, or None when the bytes name no known format.

    Example:
        >>> detect_exe_type(b"MZ\\x90\\x00")
        <ExeType.PE: 'pe'>
        >>> detect_exe_type(bytes.fromhex("cafebabe00000034")) is None
        True
    """
    for prefix, exe_type in _PREFIXES:
        if head.startswith(prefix):
            return exe_type
    return ExeType.MACHO if _is_fat_macho(head) else None


__all__ = ["EXE_HEAD_BYTES", "FAT_ARCH_MAX", "detect_exe_type"]
