"""Immutable records of a snapshot: one entry, one root, the options and the run metadata.

Every record is a frozen, slotted, keyword-only dataclass, so a field reorder can never shift
values between fields and a record handed between layers cannot be changed on the way.

Field rules every producer follows:

* ``FileRecord.rel_path`` is relative to the root with ``/`` separators; the root itself is ``"."``.
* ``FileRecord.size`` is set only for ``EntryKind.FILE``.
* ``FileRecord.file_id`` is the decimal text of ``st_ino`` (a Windows file id can exceed a
  signed 64-bit integer).
* ``FileRecord.name_key`` is None when every path component below the root is valid text; else
  the lower-case hex of the raw names below the root joined with ``/``. It tells apart two
  entries whose ``rel_path`` came out equal, so it is part of the name a diff pairs entries by. A
  diff names two raw names that differ as the changed field ``name``, never as ``name_key``.
* ``FileRecord.error`` is the class name of the exception that made the entry unreadable.
* The times ``mtime_ns``, ``ctime_ns``, ``atime_ns`` and ``birth_ns`` are the exact
  nanosecond counts ``os.stat`` reports, also outside the signed 64-bit range (a time before
  1678 or after 2262; see :func:`fits_signed_64`), so two such times still compare. None means
  the source does not provide the time.
* ``SnapshotMeta.atime_policy`` is ``"o_noatime_where_permitted"`` on Linux, else
  ``"not_guaranteed"``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from .enums import (
    Capability,
    EntryKind,
    EntrySetOption,
    ExeType,
    HashAlgorithm,
    HashOption,
    HashState,
    OwnRole,
    SourceKind,
)

#: The smallest time, in nanoseconds since the epoch, a store column holds (signed 64-bit minimum).
TIME_NS_MIN: Final = -(2**63)
#: The largest time, in nanoseconds since the epoch, a store column holds (signed 64-bit maximum).
TIME_NS_MAX: Final = 2**63 - 1


def fits_signed_64(value: int) -> bool:
    """Tell whether the time *value* fits a signed 64-bit integer, the integer a store column holds.

    A filesystem can hold a time whose nanosecond count does not fit (``touch -d 2300-01-01``).
    A record keeps such a time exactly; the store writes it beside its column (see
    ``adapters/store/snapshot.py``).

    Args:
        value: A time in nanoseconds since the epoch, as ``os.stat`` reports it.

    Returns:
        True when *value* lies within ``TIME_NS_MIN`` to ``TIME_NS_MAX``.

    Example:
        >>> fits_signed_64(TIME_NS_MAX), fits_signed_64(TIME_NS_MAX + 1), fits_signed_64(TIME_NS_MIN - 1)
        (True, False, False)
    """
    return TIME_NS_MIN <= value <= TIME_NS_MAX


@dataclass(frozen=True, slots=True, kw_only=True)
class FileRecord:
    """One filesystem entry below a snapshot root.

    Example:
        >>> record = FileRecord(rel_path=".", kind=EntryKind.DIR)
        >>> record.hash_state.value, record.size
        ('not_applicable', None)
    """

    rel_path: str
    kind: EntryKind
    size: int | None = None
    mode: int | None = None
    uid: int | None = None
    gid: int | None = None
    owner: str | None = None
    group: str | None = None
    win_attributes: int | None = None
    reparse_tag: int | None = None
    link_target: str | None = None
    file_id: str | None = None
    name_key: str | None = None
    nlink: int | None = None
    mtime_ns: int | None = None
    ctime_ns: int | None = None
    atime_ns: int | None = None
    birth_ns: int | None = None
    acl_hash: str | None = None
    acl_text: str | None = None
    exe_type: ExeType | None = None
    signature: str | None = None
    hash_state: HashState = HashState.NOT_APPLICABLE
    content_hash: str | None = None
    text_content: str | None = None
    error: str | None = None

    @property
    def has_content_to_read(self) -> bool:
        """Whether a snapshot reads this entry's content: a regular file the walk recorded without an error.

        The content reader passes every other entry through unread, so the read-ahead window
        reserves text only for an entry this answers True for.

        Example:
            >>> FileRecord(rel_path="a", kind=EntryKind.FILE).has_content_to_read
            True
            >>> FileRecord(rel_path="d", kind=EntryKind.DIR).has_content_to_read
            False
            >>> FileRecord(rel_path="a", kind=EntryKind.FILE, error="PermissionError").has_content_to_read
            False
        """
        return self.kind is EntryKind.FILE and self.error is None


@dataclass(frozen=True, slots=True, kw_only=True)
class RootInfo:
    """One root of a snapshot: its label, where it was read and what it can provide.

    Example:
        >>> root = RootInfo(
        ...     label="data",
        ...     source_kind=SourceKind.PATH,
        ...     os_path="/tmp/data",
        ...     fs_type=None,
        ...     case_insensitive=False,
        ...     capabilities=frozenset({Capability.MODE}),
        ... )
        >>> Capability.ACL in root.capabilities
        False
    """

    label: str
    source_kind: SourceKind
    os_path: str
    fs_type: str | None
    case_insensitive: bool
    capabilities: frozenset[Capability]


@dataclass(frozen=True, slots=True, kw_only=True)
class SnapshotOptions:
    """The options a snapshot was taken with.

    Example:
        >>> SnapshotOptions().excludes
        ()
    """

    max_hash_size: int | None = None
    keep_text_under: int | None = None
    one_file_system: bool = False
    signatures: bool = False
    excludes: tuple[str, ...] = ()
    system: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class SnapshotMeta:
    """Metadata of one snapshot run: tool, host, times, algorithm and options."""

    tool_version: str
    host: str
    os: str
    os_release: str
    started_utc: str
    finished_utc: str
    hash_algorithm: HashAlgorithm
    options: SnapshotOptions
    self_paths: tuple[str, ...]
    atime_policy: str
    self_programs: tuple[str, ...] = ()


def _entry_set_value(options: SnapshotOptions, option: EntrySetOption) -> object:
    """The value of *option* in *options*."""
    # No wildcard case: pyright strict (reportMatchNotExhaustive) refuses a member left without one.
    match option:
        case EntrySetOption.ONE_FILE_SYSTEM:
            return options.one_file_system
        case EntrySetOption.EXCLUDES:
            return options.excludes


def differing_entry_set_options(old: SnapshotOptions, new: SnapshotOptions) -> tuple[EntrySetOption, ...]:
    """Name the options two snapshots were taken with differently that change which entries are walked.

    Only these can make an entry one snapshot recorded missing from the other, so that a diff
    reports it as added or deleted. ``excludes`` is compared in order: a later ``!`` rule overrides
    an earlier one.

    Args:
        old: The options of the earlier snapshot.
        new: The options of the later snapshot.

    Returns:
        The differing options in :class:`EntrySetOption` order; empty when all agree.

    Example:
        >>> differing_entry_set_options(SnapshotOptions(), SnapshotOptions(keep_text_under=1, excludes=("*.log",)))
        (<EntrySetOption.EXCLUDES: 'excludes'>,)
    """
    return tuple(option for option in EntrySetOption if _entry_set_value(old, option) != _entry_set_value(new, option))


def hashes_comparable(old: SnapshotMeta, new: SnapshotMeta) -> bool:
    """Whether a diff of the two snapshots can compare a file's content by its hash.

    Args:
        old: The metadata of the earlier snapshot.
        new: The metadata of the later snapshot.

    Returns:
        True when both hashed content with the same algorithm, and that algorithm is not ``none``.

    Example:
        >>> meta = SnapshotMeta(
        ...     tool_version="0", host="h", os="linux", os_release="0", started_utc="", finished_utc="",
        ...     hash_algorithm=HashAlgorithm.SHA256, options=SnapshotOptions(), self_paths=(), atime_policy="",
        ... )
        >>> hashes_comparable(meta, meta)
        True
    """
    return old.hash_algorithm == new.hash_algorithm and old.hash_algorithm is not HashAlgorithm.NONE


def differing_hash_options(old: SnapshotMeta, new: SnapshotMeta) -> tuple[HashOption, ...]:
    """Name the hash settings two snapshots differ in that keep files from a content compare.

    A different algorithm (``none`` on one side included) leaves no file comparable by content.
    A different ``max_hash_size`` leaves the files one side hashed and the other did not; it is
    named only when the algorithms would otherwise let content be compared: under different
    algorithms nothing is compared anyway, and without hashing on both sides neither limit
    hashed a file.

    Args:
        old: The metadata of the earlier snapshot.
        new: The metadata of the later snapshot.

    Returns:
        The differing settings in :class:`HashOption` order; empty when content is compared alike.
    """
    if old.hash_algorithm != new.hash_algorithm:
        return (HashOption.HASH_ALGORITHM,)
    if hashes_comparable(old, new) and old.options.max_hash_size != new.options.max_hash_size:
        return (HashOption.MAX_HASH_SIZE,)
    return ()


@dataclass(frozen=True, slots=True, kw_only=True)
class OwnEntry:
    """The exact name of one entry of a root that is sysdelta's own: its output, or the folder holding it.

    A run knows which files it writes, so it records their names as the walk of the root spells
    them. A comparison later takes only these exact names for sysdelta's own, never a name that
    merely looks like one.

    Attributes:
        rel_path: The path relative to the root, as :attr:`FileRecord.rel_path` spells it.
        name_key: The raw name, as :attr:`FileRecord.name_key` keeps it.
        role: Whether the entry is the output or the folder holding it.

    Example:
        >>> OwnEntry(rel_path="out/a.sdsnap", role=OwnRole.FILE).name_key is None
        True
    """

    rel_path: str
    name_key: str | None = None
    role: OwnRole


def raw_path(entry: FileRecord | OwnEntry) -> bytes:
    """Return the entry's path as bytes, so that two names compare exactly even where one is not valid text.

    Example:
        >>> raw_path(OwnEntry(rel_path="out/a.sdsnap", role=OwnRole.FILE))
        b'out/a.sdsnap'
    """
    return entry.rel_path.encode() if entry.name_key is None else bytes.fromhex(entry.name_key)


def own_name(entry: FileRecord | OwnEntry) -> bytes:
    """Return the last part of the entry's path, as bytes: its name without the folders above it.

    Example:
        >>> own_name(OwnEntry(rel_path="out/a.sdsnap", role=OwnRole.FILE))
        b'a.sdsnap'
    """
    return raw_path(entry).rpartition(b"/")[2]


def file_ids_differ(old: FileRecord, new: FileRecord) -> bool:
    """Tell whether both file ids are known and differ, which shows two files or two folders.

    Example:
        >>> known = FileRecord(rel_path="a", kind=EntryKind.FILE, file_id="1")
        >>> other = FileRecord(rel_path="a", kind=EntryKind.FILE, file_id="2")
        >>> unknown = FileRecord(rel_path="a", kind=EntryKind.FILE)
        >>> file_ids_differ(known, other), file_ids_differ(known, known), file_ids_differ(known, unknown)
        (True, False, False)
    """
    return old.file_id is not None and new.file_id is not None and old.file_id != new.file_id


__all__ = [
    "TIME_NS_MAX",
    "TIME_NS_MIN",
    "FileRecord",
    "OwnEntry",
    "RootInfo",
    "SnapshotMeta",
    "SnapshotOptions",
    "differing_entry_set_options",
    "differing_hash_options",
    "file_ids_differ",
    "fits_signed_64",
    "hashes_comparable",
    "own_name",
    "raw_path",
]
