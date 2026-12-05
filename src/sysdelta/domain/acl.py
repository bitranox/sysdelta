"""Readable text of a Linux POSIX ACL extended attribute value.

The value of ``system.posix_acl_access`` is a little-endian ``u32`` version followed by
entries of ``u16 tag, u16 perm, u32 id``.

Example:
    >>> raw = bytes.fromhex("02000000" "01000600ffffffff" "04000400ffffffff" "20000400ffffffff")
    >>> format_posix_acl(raw)
    'u::rw-,g::r--,o::r--'
"""

from __future__ import annotations

from typing import Final

POSIX_ACL_VERSION: Final = 2

_HEADER_SIZE: Final = 4
_ENTRY_SIZE: Final = 8
_TAG_END: Final = 2
_PERM_END: Final = 4

_TAG_USER_OBJ: Final = 0x01
_TAG_USER: Final = 0x02
_TAG_GROUP_OBJ: Final = 0x04
_TAG_GROUP: Final = 0x08
_TAG_MASK: Final = 0x10
_TAG_OTHER: Final = 0x20

# Tag -> (prefix letter, whether the entry names an id).
_TAGS: Final[tuple[tuple[int, str, bool], ...]] = (
    (_TAG_USER_OBJ, "u", False),
    (_TAG_USER, "u", True),
    (_TAG_GROUP_OBJ, "g", False),
    (_TAG_GROUP, "g", True),
    (_TAG_MASK, "m", False),
    (_TAG_OTHER, "o", False),
)

_PERM_BITS: Final = ((4, "r"), (2, "w"), (1, "x"))


def _perm_text(perm: int) -> str:
    return "".join(letter if perm & bit else "-" for bit, letter in _PERM_BITS)


def _entry_text(entry: bytes) -> str | None:
    """Render one 8-byte entry, or None for an unknown tag."""
    tag = int.from_bytes(entry[:_TAG_END], "little")
    perm = int.from_bytes(entry[_TAG_END:_PERM_END], "little")
    ident = int.from_bytes(entry[_PERM_END:_ENTRY_SIZE], "little")
    for known, letter, named in _TAGS:
        if tag == known:
            qualifier = str(ident) if named else ""
            return f"{letter}:{qualifier}:{_perm_text(perm)}"
    return None


def format_posix_acl(raw: bytes) -> str | None:
    """Render a POSIX ACL xattr value as ``getfacl``-style short text.

    Args:
        raw: The attribute value as read from the filesystem.

    Returns:
        The entries in stored order joined by ``,`` (each a prefix such as ``u::`` or
        ``g:<id>:`` plus ``rwx`` letters with ``-`` for a missing bit), or None for a wrong
        version, a length that is not ``4 + 8*n``, or an unknown tag.

    Example:
        >>> format_posix_acl(bytes.fromhex("02000000" "02000700e8030000"))
        'u:1000:rwx'
        >>> format_posix_acl(b"\\x02\\x00\\x00") is None
        True
    """
    if len(raw) < _HEADER_SIZE or (len(raw) - _HEADER_SIZE) % _ENTRY_SIZE:
        return None
    if int.from_bytes(raw[:_HEADER_SIZE], "little") != POSIX_ACL_VERSION:
        return None
    parts: list[str] = []
    for start in range(_HEADER_SIZE, len(raw), _ENTRY_SIZE):
        text = _entry_text(raw[start : start + _ENTRY_SIZE])
        if text is None:
            return None
        parts.append(text)
    return ",".join(parts)


__all__ = ["POSIX_ACL_VERSION", "format_posix_acl"]
