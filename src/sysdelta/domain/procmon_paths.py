r"""Under which key a path of a Process Monitor log and a change of a diff meet.

Both sides spell the same thing in several ways: a log writes ``C:\Work\A.TXT`` as the program wrote it, names the
running user's hive ``HKCU`` and a part of the machine's hive ``HKCR``. Every rule here gives one key per
file, key or value, its names separated by :data:`SEPARATOR`, so a folder or a registry key and all below it
are one unbroken run in sorted order.

Example:
    >>> event_subject(SubjectKind.FILE, "C:\\Work\\A.TXT") == event_subject(SubjectKind.FILE, "c:/work/a.txt")
    True
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, NamedTuple

from .enums import DiffCategory, SubjectKind
from .paths import safe_text
from .registry import MATCH_SEPARATOR, registry_match_key, safe_name

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

#: Separates the names in a key; no name of a file, key or value keeps this character.
SEPARATOR: Final = MATCH_SEPARATOR

# Every folder or key around a name is looked up by its full path, so what one event costs grows with the length of its
# path times the number of names in it. Windows allows a path 32,767 characters, which is up to 16,383 names.
#: The most characters of a key: the longest path Windows takes.
MAX_KEY_LENGTH: Final = 32_767
#: The most names in a key. Registry keys lie at most 512 deep; a value adds one name and ``HKCC`` stands for five. For
#: files Windows sets no such limit, but the 260 characters of an ordinary path hold at most 130 names.
MAX_KEY_NAMES: Final = 520


class Subject(NamedTuple):
    r"""One file, key or value, under the key it is looked up by.

    Attributes:
        kind: What it is; a value and a key can share a key text.
        key: Its names, separated by :data:`SEPARATOR`.

    Example:
        >>> Subject(SubjectKind.FILE, "c:\x01work").kind.value
        'file'
    """

    kind: SubjectKind
    key: str


class EventSubject(NamedTuple):
    """What the path of an event names.

    Attributes:
        subject: The file, key or value.
        stream: Whether the path named a stream of the file.

    Example:
        >>> event_subject(SubjectKind.FILE, "C:/work/a.txt:note").stream
        True
    """

    subject: Subject
    stream: bool


class RowSubject(NamedTuple):
    """One name under which a change is looked up.

    Attributes:
        subject: The file, key or value.
        value_key: The key a value lies in; None for a file or a key.

    Example:
        >>> RowSubject(Subject(SubjectKind.KEY, "HKCU"), None).value_key is None
        True
    """

    subject: Subject
    value_key: Subject | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ChangeRow:
    r"""One change of a diff, as far as a log can explain it.

    Attributes:
        change_id: The number of the change in the diff.
        root: The label of its root.
        path: The full path of the file or key, as the snapshot holds it.
        value_name: The name of the value, ``""`` for the default value; None for a file or a key.
        category: What changed.
        noise: Whether the diff calls the change noise.
        volatile: Whether the diff calls the path volatile.
        changed: The names of the fields that differ.
        is_registry: Whether it is a key or a value.
        old_path: The full path on the old side when it differs from *path*, else None.

    Example:
        >>> row = ChangeRow(
        ...     change_id=1, root="HKLM\\SOFTWARE", path="HKLM\\SOFTWARE\\App", value_name="v",
        ...     category=DiffCategory.ADDED, noise=False, volatile=False, changed=(), is_registry=True, old_path=None,
        ... )
        >>> [found.subject.key for found in row_subjects(row, user_sid=None)]
        ['HKLM\x01SOFTWARE\x01APP\x01V']
    """

    change_id: int
    root: str
    path: str
    value_name: str | None
    category: DiffCategory
    noise: bool
    volatile: bool
    changed: tuple[str, ...]
    is_registry: bool
    old_path: str | None


_DRIVE_RE: Final = re.compile(r"[A-Za-z]:")
#: The names a log gives the roots of the registry. A key may be called "HKfoo", which is none of them.
_ROOT_NAME_RE: Final = re.compile(r"HK(?:LM|CU|CR|CC|U)(?=\\|\Z)")
_COMPLETE_FILE_RE: Final = re.compile(r"[A-Za-z]:\\|\\\?\?\\|\\\\")
_DEVICE_PREFIXES: Final = ("\\??\\", "\\\\?\\")
#: Below a device prefix this name stands for the two backslashes of a network path.
_UNC: Final = "UNC\\"

_CURRENT_CONTROL_SET: Final = registry_match_key("HKLM\\SYSTEM\\CurrentControlSet")
#: Other names of a part of the registry, each with the name the rest of the registry has it under.
_ALIASES: Final = tuple(
    (registry_match_key(shown), registry_match_key(stored))
    for shown, stored in (
        ("HKCR", "HKLM\\SOFTWARE\\Classes"),
        ("HKCC", "HKLM\\SYSTEM\\CurrentControlSet\\Hardware Profiles\\Current"),
        ("HKU\\S-1-5-18", "HKU\\.DEFAULT"),
    )
)
_CONTROL_SET_RE: Final = re.compile(f"HKLM{SEPARATOR}SYSTEM{SEPARATOR}CONTROLSET[0-9]{{3}}(?={SEPARATOR}|\\Z)")

_DEFAULT_VALUE: Final = "(Default)"

_USER_HIVE_RE: Final = re.compile(r"HKU\\(S-1-[0-9]+(?:-[0-9]+)+)(_Classes)?(?=\\|\Z)", re.IGNORECASE | re.ASCII)
#: LocalSystem, LocalService and NetworkService: accounts of Windows, not users.
_SERVICE_SIDS: Final = frozenset({"S-1-5-18", "S-1-5-19", "S-1-5-20"})


def _moved_below(key: str, *, top: str, new_top: str) -> str | None:
    """Return *key* with *top* replaced by *new_top*, None when it is neither *top* nor below it."""
    return new_top + key[len(top) :] if is_at_or_below(key, top) else None


def _registry_key(text: str) -> str:
    """Return the key of a registry path whose names are already written as ``safe_name`` writes them."""
    key = registry_match_key(text)
    for shown, stored in _ALIASES:
        moved = _moved_below(key, top=shown, new_top=stored)
        if moved is not None:
            return moved
    return key


def _without_device_prefix(path: str) -> str:
    r"""Return *path* as a log writes it: ``\??\C:\a`` is ``C:\a``, ``\??\UNC\server\share`` is ``\\server\share``."""
    bare = path
    for prefix in _DEVICE_PREFIXES:
        bare = bare.removeprefix(prefix)
    # Without a prefix it is a file or folder that is really called UNC.
    is_network = bare != path and bare[: len(_UNC)].upper() == _UNC
    return "\\\\" + bare[len(_UNC) :] if is_network else bare


def _split_stream(path: str) -> tuple[str, str]:
    """Return the path of the file without its device prefix, and the stream with its colon, ``""`` without one."""
    path = _without_device_prefix(path)
    drive = _DRIVE_RE.match(path)
    colon = path.find(":", drive.end() if drive else 0)
    return (path, "") if colon < 0 else (path[:colon], path[colon:])


def _file_subject(path: str) -> EventSubject:
    name, stream = _split_stream(path)
    key = safe_text(name).replace("\\", SEPARATOR).replace("/", SEPARATOR)
    subject = Subject(SubjectKind.FILE, key.rstrip(SEPARATOR).casefold())
    # "::$DATA" spells out the unnamed stream, which is the content of the file itself.
    return EventSubject(subject, stream=bool(stream) and not stream.startswith("::"))


def event_subject(kind: SubjectKind, path: str) -> EventSubject:
    r"""Return what the path of an event names.

    Args:
        kind: What the event is about, as :func:`kind_of_operation` tells.
        path: The path as the log holds it.

    Returns:
        The file, key or value, and whether the path named a stream of the file.

    Example:
        >>> event_subject(SubjectKind.KEY, "HKCR\\.txt").subject.key
        'HKLM\x01SOFTWARE\x01CLASSES\x01.TXT'
        >>> event_subject(SubjectKind.FILE, "C:\\work\\a.txt:note").subject.key
        'c:\x01work\x01a.txt'
        >>> event_subject(SubjectKind.FILE, "\\??\\UNC\\srv\\share\\a.txt").subject.key
        '\x01\x01srv\x01share\x01a.txt'
    """
    if kind == SubjectKind.FILE:
        return _file_subject(path)
    return EventSubject(Subject(kind, _registry_key(safe_name(path))), stream=False)


def moved_path(kind: SubjectKind, old: str, new: str) -> str:
    r"""Return the full path a rename or a link gives.

    Args:
        kind: What is renamed.
        old: The path of the event.
        new: The new name as the log holds it: a full path, a name beside *old*, or a stream of the file *old*
            (``:name``).

    Returns:
        The full new path.

    Example:
        >>> moved_path(SubjectKind.KEY, "HKCU\\Software\\Old", "New")
        'HKCU\\Software\\New'
        >>> moved_path(SubjectKind.FILE, "C:\\work\\a.txt", "C:\\b.txt")
        'C:\\b.txt'
        >>> moved_path(SubjectKind.FILE, "C:\\work\\a.txt", ":note")
        'C:\\work\\a.txt:note'
    """
    if kind == SubjectKind.FILE and new.startswith(":"):
        return _split_stream(old)[0] + new
    complete = (
        _COMPLETE_FILE_RE.match(new) is not None if kind == SubjectKind.FILE else _ROOT_NAME_RE.match(new) is not None
    )
    if complete:
        return new
    parent, separator, _ = old.rpartition("\\")
    return parent + separator + new


def ancestors(key: str) -> Iterator[str]:
    r"""Yield the keys of the folders or registry keys *key* lies in, nearest first.

    Example:
        >>> list(ancestors("c:\x01a\x01b"))
        ['c:\x01a', 'c:']
    """
    while (end := key.rfind(SEPARATOR)) > 0:
        key = key[:end]
        yield key


def is_beyond_bounds(key: str) -> bool:
    r"""Tell whether *key* is longer or has more names than any path a program really uses.

    Example:
        >>> is_beyond_bounds("c:\x01work\x01a.txt"), is_beyond_bounds("c:" + "\x01d" * 16_000)
        (False, True)
    """
    return len(key) > MAX_KEY_LENGTH or key.count(SEPARATOR) >= MAX_KEY_NAMES


def is_at_or_below(key: str, top: str) -> bool:
    r"""Tell whether *key* is *top* or lies below it.

    Example:
        >>> is_at_or_below("c:\x01a\x01b", "c:\x01a"), is_at_or_below("c:\x01ab", "c:\x01a")
        (True, False)
    """
    return key == top or key.startswith(top + SEPARATOR)


def _registry_names(key: str, user_sid: str | None) -> Iterator[str]:
    """Yield every key a log can hold the registry key *key* under."""
    yield key
    control_set = _CONTROL_SET_RE.match(key)
    if control_set is not None:
        yield _CURRENT_CONTROL_SET + key[control_set.end() :]
    if user_sid is None:
        return
    hive = registry_match_key(f"HKU\\{user_sid}")
    for top, shown in ((hive, "HKCU"), (f"{hive}_CLASSES", "HKCU\\Software\\Classes")):
        moved = _moved_below(key, top=top, new_top=registry_match_key(shown))
        if moved is not None:
            yield moved


def hive_keys(label: str, *, user_sid: str | None) -> tuple[str, ...]:
    r"""Return every key a log can hold the registry root *label* under, its own first.

    Args:
        label: The label of a registry root, as the snapshot holds it.
        user_sid: The SID of the user a log calls ``HKCU``; None when that is not known.

    Returns:
        The keys.

    Example:
        >>> hive_keys("HKU\\S-1-5-21-1-2-3-1001_Classes", user_sid="S-1-5-21-1-2-3-1001")
        ('HKU\x01S-1-5-21-1-2-3-1001_CLASSES', 'HKCU\x01SOFTWARE\x01CLASSES')
    """
    return tuple(_registry_names(_registry_key(label), user_sid))


def _value_subject(key: str, value_name: str) -> RowSubject:
    name = registry_match_key(value_name or _DEFAULT_VALUE)
    return RowSubject(Subject(SubjectKind.VALUE, key + SEPARATOR + name), Subject(SubjectKind.KEY, key))


def row_subjects(row: ChangeRow, *, user_sid: str | None) -> tuple[RowSubject, ...]:
    r"""Return every name under which a log can hold the thing that changed.

    Args:
        row: A change of the diff.
        user_sid: The SID of the user a log calls ``HKCU``; None when that is not known.

    Returns:
        The names, each once, that of the change itself first.

    Example:
        >>> row = ChangeRow(
        ...     change_id=1, root="C:", path="C:\\work\\b.txt", value_name=None, category=DiffCategory.MODIFIED,
        ...     noise=False, volatile=False, changed=("name",), is_registry=False, old_path="C:\\work\\a.txt",
        ... )
        >>> [found.subject.key for found in row_subjects(row, user_sid=None)]
        ['c:\x01work\x01b.txt', 'c:\x01work\x01a.txt']
    """
    if not row.is_registry:
        paths = (row.path,) if row.old_path is None else (row.path, row.old_path)
        files = dict.fromkeys(event_subject(SubjectKind.FILE, path).subject for path in paths)
        return tuple(RowSubject(subject, None) for subject in files)
    # The snapshot holds the names as safe_name writes them, and safe_name escapes its own escape character.
    keys = _registry_names(_registry_key(row.path), user_sid)
    if row.value_name is None:
        return tuple(RowSubject(Subject(SubjectKind.KEY, key), None) for key in keys)
    return tuple(_value_subject(key, row.value_name) for key in keys)


def kind_of_operation(name: str) -> SubjectKind:
    """Return what the path of an operation names.

    Example:
        >>> [kind_of_operation(name).value for name in ("WriteFile", "RegCreateKey", "RegSetValue")]
        ['file', 'key', 'value']
    """
    if not name.startswith("Reg"):
        return SubjectKind.FILE
    return SubjectKind.VALUE if name.endswith("Value") else SubjectKind.KEY


def _user_sid(found: re.Match[str] | None) -> str | None:
    """Return the SID of a user hive's name, None for an account of Windows itself."""
    if found is None:
        return None
    sid = found.group(1).upper()
    return None if sid in _SERVICE_SIDS else sid


def user_sids(labels: Iterable[str]) -> tuple[str, ...]:
    r"""Return the SIDs of the users whose hives are among *labels*.

    Args:
        labels: The labels of the roots of a diff.

    Returns:
        Each SID once, in the order of the labels. A ``_Classes`` hive belongs to a user counted already.

    Example:
        >>> user_sids(["HKLM\\SOFTWARE", "HKU\\.DEFAULT", "HKU\\S-1-5-21-1-2-3-1001"])
        ('S-1-5-21-1-2-3-1001',)
    """
    hives = (_USER_HIVE_RE.fullmatch(label) for label in labels)
    sids = (_user_sid(found) for found in hives if found is not None and found.group(2) is None)
    return tuple(dict.fromkeys(sid for sid in sids if sid is not None))


def shown_sid(path: str) -> str | None:
    r"""Return the SID of the user in whose hive *path* lies, when it names the hive by the SID.

    A log calls the hive of the user it was recorded by ``HKCU``, so a SID it shows belongs to another user.

    Args:
        path: The path of an event.

    Returns:
        The SID, or None for a path elsewhere.

    Example:
        >>> shown_sid("HKU\\S-1-5-21-1-2-3-1001\\Software"), shown_sid("HKCU\\Software")
        ('S-1-5-21-1-2-3-1001', None)
    """
    return _user_sid(_USER_HIVE_RE.match(path))


__all__ = [
    "MAX_KEY_LENGTH",
    "MAX_KEY_NAMES",
    "SEPARATOR",
    "ChangeRow",
    "EventSubject",
    "RowSubject",
    "Subject",
    "ancestors",
    "event_subject",
    "hive_keys",
    "is_at_or_below",
    "is_beyond_bounds",
    "kind_of_operation",
    "moved_path",
    "row_subjects",
    "shown_sid",
    "user_sids",
]
