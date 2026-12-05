"""Immutable records of a snapshot: one entry, one root, the options and the run metadata.

Every record is a frozen, slotted, keyword-only dataclass, so a field reorder can never shift
values between fields and a record handed between layers cannot be changed on the way.

Field rules every producer follows:

* ``FileRecord.rel_path`` is relative to the root with ``/`` separators; the root itself is ``"."``.
* ``FileRecord.size`` is set only for ``EntryKind.FILE``.
* ``FileRecord.file_id`` is the decimal text of ``st_ino`` (a Windows file id can exceed a
  signed 64-bit integer).
* ``FileRecord.name_key`` is None when every path component below the root is valid text; else
  the lower-case hex of the raw names below the root joined with ``/``. It only tells apart two
  entries whose ``rel_path`` came out equal and is never compared by the diff.
* ``FileRecord.error`` is the class name of the exception that made the entry unreadable.
* The times ``mtime_ns``, ``ctime_ns``, ``atime_ns`` and ``birth_ns`` are None when the
  value does not fit a signed 64-bit integer (a time before 1678 or after 2262): the store
  holds 64-bit integers, and one such file must not stop the snapshot. See :func:`stored_time_ns`.
* ``SnapshotMeta.atime_policy`` is ``"o_noatime_where_permitted"`` on Linux, else
  ``"not_guaranteed"``.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Final

from .enums import Capability, EntryKind, ExeType, HashAlgorithm, HashState, SourceKind

#: The smallest time, in nanoseconds since the epoch, a record keeps (signed 64-bit minimum).
TIME_NS_MIN: Final = -(2**63)
#: The largest time, in nanoseconds since the epoch, a record keeps (signed 64-bit maximum).
TIME_NS_MAX: Final = 2**63 - 1


def stored_time_ns(value: int) -> int | None:
    """Return *value* when it fits a signed 64-bit integer, else None.

    A filesystem can hold a time whose nanosecond count does not fit (``touch -d 2300-01-01``);
    such a time is recorded as unknown instead of stopping the snapshot.

    Args:
        value: A time in nanoseconds since the epoch, as ``os.stat`` reports it.

    Returns:
        *value*, or None when it lies outside ``TIME_NS_MIN`` to ``TIME_NS_MAX``.

    Example:
        >>> stored_time_ns(1), stored_time_ns(2**63)
        (1, None)
    """
    if TIME_NS_MIN <= value <= TIME_NS_MAX:
        return value
    return None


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


def differing_options(old: SnapshotMeta, new: SnapshotMeta) -> tuple[str, ...]:
    """Name the recorded options two snapshots were taken with differently.

    ``hash_algorithm`` comes first, then every :class:`SnapshotOptions` field in declaration
    order, so a field added to the options is compared without a change here. ``excludes`` is
    compared in order: a later ``!`` rule overrides an earlier one.

    Args:
        old: The metadata of the earlier snapshot.
        new: The metadata of the later snapshot.

    Returns:
        The names of the options whose values differ; empty when all agree.

    Example:
        >>> from dataclasses import replace
        >>> base = SnapshotMeta(tool_version="1", host="h", os="linux", os_release="r",
        ...                     started_utc="s", finished_utc="f", hash_algorithm=HashAlgorithm.SHA256,
        ...                     options=SnapshotOptions(), self_paths=(), atime_policy="not_guaranteed")
        >>> differing_options(base, replace(base, options=SnapshotOptions(excludes=("*.log",))))
        ('excludes',)
    """
    names = ["hash_algorithm"] if old.hash_algorithm is not new.hash_algorithm else []
    names.extend(
        field.name
        for field in fields(SnapshotOptions)
        if getattr(old.options, field.name) != getattr(new.options, field.name)
    )
    return tuple(names)


__all__ = [
    "TIME_NS_MAX",
    "TIME_NS_MIN",
    "FileRecord",
    "RootInfo",
    "SnapshotMeta",
    "SnapshotOptions",
    "differing_options",
    "stored_time_ns",
]
