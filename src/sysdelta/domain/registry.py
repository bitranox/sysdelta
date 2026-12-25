r"""The registry records of a snapshot, their names, their readable data and their comparison.

A registry walk yields a flat stream: a key, its values, then its subkeys. Every record names its key by
a number, so a walk never collects the values of a key, however many there are.

Names are stored as text that can be told apart: Windows allows a NUL and unpaired surrogates in a name,
which a store or a terminal cannot hold. :func:`safe_name` writes such a character as U+241B followed by
four hex digits, and U+241B itself the same way, so two different names never share a text.

Example:
    >>> data_text(4, bytes([42, 0, 0, 0]))
    '42'
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Literal

from .classify import NAME_FIELD, Classification
from .enums import DiffCategory

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

#: Stands before the four hex digits of a character a name cannot be stored with.
NAME_ESCAPE: Final = chr(0x241B)
#: Separates the names of a path in a match key. It sorts before every character a name keeps, so all
#: keys below a key follow it directly.
MATCH_SEPARATOR: Final = "\x01"

_UNSAFE_NAME_RE: Final = re.compile(f"[\x00\x01{chr(0xD800)}-{chr(0xDFFF)}{NAME_ESCAPE}]")

#: Windows counts from 1601 in 100 ns steps; this many of them lie before 1970.
_FILETIME_1970: Final = 116444736000000000

_HEX_PREFIX: Final = "hex:"

_TYPE_NAMES: Final = (
    "REG_NONE",
    "REG_SZ",
    "REG_EXPAND_SZ",
    "REG_BINARY",
    "REG_DWORD",
    "REG_DWORD_BIG_ENDIAN",
    "REG_LINK",
    "REG_MULTI_SZ",
    "REG_RESOURCE_LIST",
    "REG_FULL_RESOURCE_DESCRIPTOR",
    "REG_RESOURCE_REQUIREMENTS_LIST",
    "REG_QWORD",
)


@dataclass(frozen=True, slots=True, kw_only=True)
class RegistryKeyRecord:
    """One registry key.

    Attributes:
        key_no: The number of the key within its root; the records that belong to it carry the same one.
        path: The path below the root, ``""`` for the root key, as :func:`join_key_path` builds it.
        last_write: The raw Windows time of the last write; None when the key could not be read.
        error: Why the key could not be read, or what in it is damaged.
        unread: Whether its values and subkeys are unknown.

    Example:
        >>> RegistryKeyRecord(key_no=0, path="", last_write=1).error is None
        True
    """

    key_no: int
    path: str
    last_write: int | None
    error: str | None = None
    unread: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class RegistryValueRecord:
    """One value of a registry key.

    Attributes:
        key_no: The number of the key that holds it.
        name: The name as :func:`safe_name` writes it, ``""`` for the default value.
        reg_type: The stored 32-bit type.
        size: The number of data bytes.
        data: The data; None when it is larger than the snapshot keeps.
        data_hash: The SHA-256 of the whole data.

    Example:
        >>> value = RegistryValueRecord(key_no=0, name="", reg_type=1, size=0, data=b"", data_hash=b"")
        >>> value.name
        ''
    """

    key_no: int
    name: str
    reg_type: int
    size: int
    data: bytes | None
    data_hash: bytes


@dataclass(frozen=True, slots=True, kw_only=True)
class RegistryKeyFailure:
    """An error met in a key after its record was passed on.

    Attributes:
        key_no: The number of the key.
        error: What went wrong.
        unread: Whether the rest of the key is unknown, not only single damaged records.
    """

    key_no: int
    error: str
    unread: bool


RegistryItem = RegistryKeyRecord | RegistryValueRecord | RegistryKeyFailure


def _escaped(char: str) -> str:
    return f"{NAME_ESCAPE}{ord(char):04x}"


def safe_name(name: str) -> str:
    r"""Return *name* as text a store can hold, different for every different name.

    Args:
        name: The exact name; it can hold NUL characters and lone surrogates.

    Returns:
        The name with U+0000, U+0001, surrogates and U+241B written as U+241B and four hex digits.

    Example:
        >>> safe_name("Run")
        'Run'
        >>> ascii(safe_name("a\x00b"))
        "'a\\u241b0000b'"
    """
    return _UNSAFE_NAME_RE.sub(lambda found: _escaped(found.group()), name)


def join_key_path(parent: str, name: str) -> str:
    r"""Return the path of the subkey *name* of the key at *parent*.

    A backslash inside a key name, which only a damaged or crafted hive holds, is escaped as well.

    Example:
        >>> join_key_path("", "Vendor"), join_key_path("Vendor", "App")
        ('Vendor', 'Vendor\\App')
    """
    own = safe_name(name).replace("\\", _escaped("\\"))
    return f"{parent}\\{own}" if parent else own


def full_key_path(label: str, path: str) -> str:
    r"""Return the full path of the key *path* of the root *label*.

    Example:
        >>> full_key_path("HKLM\\SOFTWARE", "Vendor\\App"), full_key_path("HKLM\\SOFTWARE", "")
        ('HKLM\\SOFTWARE\\Vendor\\App', 'HKLM\\SOFTWARE')
    """
    return f"{label}\\{path}" if path else label


def windows_upper(text: str) -> str:
    """Return *text* in upper case, one letter for one letter, as Windows compares names.

    Example:
        >>> windows_upper("Run"), windows_upper(chr(0xDF)) == chr(0xDF)
        ('RUN', True)
    """
    if text.isascii():
        return text.upper()
    return "".join(upper if len(upper := char.upper()) == 1 else char for char in text)


def registry_match_key(text: str) -> str:
    r"""Return the key two paths, or two value names, are paired on.

    Example:
        >>> registry_match_key("Vendor\\App") == registry_match_key("VENDOR\\app")
        True
    """
    return windows_upper(text).replace("\\", MATCH_SEPARATOR)


def type_name(reg_type: int) -> str:
    """Return the name of a value type, its number in hex when it has none.

    Example:
        >>> type_name(1), type_name(0x200000)
        ('REG_SZ', '0x200000')
    """
    return _TYPE_NAMES[reg_type] if reg_type < len(_TYPE_NAMES) else hex(reg_type)


def _decoded(data: bytes) -> str | None:
    """Return the UTF-16 text of *data*, None when it is not valid."""
    try:
        return data.decode("utf-16-le")
    except UnicodeDecodeError:
        return None


def _string(data: bytes) -> str | None:
    """Return a string that ends with its only NUL."""
    text = _decoded(data)
    if not text or text.find("\0") != len(text) - 1 or text.startswith(_HEX_PREFIX):
        return None
    return text[:-1]


def _link(data: bytes) -> str | None:
    """Return the target of a link, which is stored without a NUL."""
    text = _decoded(data)
    return None if not text or "\0" in text or text.startswith(_HEX_PREFIX) else text


def _strings(data: bytes) -> str | None:
    """Return a list of non-empty strings, each ended by a NUL, the list by one more, as JSON."""
    text = _decoded(data)
    if text == "\0":
        return "[]"
    if not text or not text.endswith("\0\0"):
        return None
    parts = text[:-2].split("\0")
    return json.dumps(parts, ensure_ascii=False) if all(parts) else None


#: Size in bytes and byte order of the types that hold one number.
_INTEGER_TYPES: Final[Mapping[int, tuple[int, Literal["little", "big"]]]] = MappingProxyType(
    {4: (4, "little"), 5: (4, "big"), 11: (8, "little")}
)
_TEXT_TYPES: Final[Mapping[int, Callable[[bytes], str | None]]] = MappingProxyType(
    {1: _string, 2: _string, 6: _link, 7: _strings}
)


def _readable(reg_type: int, data: bytes) -> str | None:
    """Return the readable form of *data*, None when it has none that stands for exactly these bytes."""
    if reg_type in _INTEGER_TYPES:
        size, order = _INTEGER_TYPES[reg_type]
        return str(int.from_bytes(data, order)) if len(data) == size else None
    decode = _TEXT_TYPES.get(reg_type)
    return None if decode is None else decode(data)


def data_text(reg_type: int, data: bytes | None) -> str | None:
    r"""Return value data in readable form.

    Args:
        reg_type: The type stored with the data.
        data: The bytes, None when the snapshot did not keep them.

    Returns:
        Text, a decimal number or a JSON list of texts for the types that hold those; ``hex:`` and the
        bytes in hex for every other type, and for data that does not hold exactly what its type says.
        None for data that was not kept.

    Example:
        >>> data_text(1, "on\0".encode("utf-16-le")), data_text(1, b"\x01"), data_text(3, b"\x01\xff")
        ('on', 'hex:01', 'hex:01ff')
    """
    if data is None:
        return None
    text = _readable(reg_type, data)
    return _HEX_PREFIX + data.hex() if text is None else text


def filetime_ns(filetime: int) -> int:
    """Return a Windows time as nanoseconds since 1970.

    Example:
        >>> filetime_ns(116444736000000000)
        0
    """
    return (filetime - _FILETIME_1970) * 100


def _one_sided(old: object, new: object) -> Classification:
    """Classify an entry only one snapshot has; ``ValueError`` when neither has it."""
    if old is None and new is None:
        msg = "cannot classify a pair whose both sides are missing"
        raise ValueError(msg)
    category = DiffCategory.ADDED if old is None else DiffCategory.DELETED
    return Classification(category=category, changed=(), noise=False)


def _own_name(path: str) -> str:
    return path.rpartition("\\")[2]


def classify_key_pair(old: RegistryKeyRecord | None, new: RegistryKeyRecord | None) -> Classification | None:
    """Classify one key of the old and the new snapshot.

    Args:
        old: The key in the old snapshot, None when it is new.
        new: The key in the new snapshot, None when it is gone.

    Returns:
        The classification, or None when nothing differs. A last write alone is noise, because every
        change of a value brings one. Of a key one side could not read, only error and name are compared.

    Raises:
        ValueError: Both records are None.

    Example:
        >>> old = RegistryKeyRecord(key_no=0, path="A", last_write=1)
        >>> classify_key_pair(old, RegistryKeyRecord(key_no=0, path="A", last_write=2)).noise
        True
    """
    if old is None or new is None:
        return _one_sided(old, new)
    unread = old.unread or new.unread
    differs = {
        "error": old.error != new.error,
        "mtime_ns": not unread and old.last_write != new.last_write,
        NAME_FIELD: _own_name(old.path) != _own_name(new.path),
    }
    changed = tuple(field for field, differing in differs.items() if differing)
    if not changed:
        return None
    return Classification(category=DiffCategory.METADATA, changed=changed, noise=changed == ("mtime_ns",))


def classify_value_pair(
    old: RegistryValueRecord | None, new: RegistryValueRecord | None, *, same_last_write: bool
) -> Classification | None:
    """Classify one value of the old and the new snapshot.

    Args:
        old: The value in the old snapshot, None when it is new.
        new: The value in the new snapshot, None when it is gone.
        same_last_write: Whether the key that holds it has the same last write in both snapshots.

    Returns:
        The classification, or None when nothing differs. Changed data in a key whose last write did
        not move is ``silent``.

    Raises:
        ValueError: Both records are None.

    Example:
        >>> old = RegistryValueRecord(key_no=0, name="", reg_type=3, size=1, data=b"a", data_hash=b"1")
        >>> new = RegistryValueRecord(key_no=0, name="", reg_type=3, size=1, data=b"b", data_hash=b"2")
        >>> classify_value_pair(old, new, same_last_write=True).category.value
        'silent'
    """
    if old is None or new is None:
        return _one_sided(old, new)
    differs = {
        "data": old.data_hash != new.data_hash,
        NAME_FIELD: old.name != new.name,
        "size": old.size != new.size,
        "type": old.reg_type != new.reg_type,
    }
    changed = tuple(field for field, differing in differs.items() if differing)
    if not changed:
        return None
    if differs["data"]:
        category = DiffCategory.SILENT if same_last_write else DiffCategory.MODIFIED
    else:
        category = DiffCategory.TYPE_CHANGED if differs["type"] else DiffCategory.METADATA
    return Classification(category=category, changed=changed, noise=False)


__all__ = [
    "MATCH_SEPARATOR",
    "NAME_ESCAPE",
    "RegistryItem",
    "RegistryKeyFailure",
    "RegistryKeyRecord",
    "RegistryValueRecord",
    "classify_key_pair",
    "classify_value_pair",
    "data_text",
    "filetime_ns",
    "full_key_path",
    "join_key_path",
    "registry_match_key",
    "safe_name",
    "type_name",
    "windows_upper",
]
