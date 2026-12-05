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
* ``SnapshotMeta.atime_policy`` is ``"o_noatime_where_permitted"`` on Linux, else
  ``"not_guaranteed"``.
"""

from __future__ import annotations

from dataclasses import dataclass

from .enums import Capability, EntryKind, ExeType, HashAlgorithm, HashState, SourceKind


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


__all__ = [
    "FileRecord",
    "RootInfo",
    "SnapshotMeta",
    "SnapshotOptions",
]
