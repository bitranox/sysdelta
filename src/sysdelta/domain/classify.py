"""Diff classification of one entry pair, the self rule and the summary counts.

A pair of records for one path is classified into a :class:`~sysdelta.domain.enums.DiffCategory`
with the sorted names of the fields that differ. Only fields both roots can provide are
compared: the fields of a capability outside ``comparable`` are never looked at, so a field one
side cannot provide is never reported as a change. For the same reason an error placeholder (the
row of an entry the walk could not stat: kind ``other`` with an error and nothing else known) is
compared by its error alone, before its kind: the entry was not read, so neither its kind nor any
other field of it says anything.

The two records can carry names that differ only in case (see :mod:`~sysdelta.domain.pairing`). The
entry whose own name changed has ``name`` among its changed fields; what lies below a renamed folder
moved with it and says nothing about that.

Example:
    >>> from sysdelta.domain.enums import EntryKind
    >>> from sysdelta.domain.records import FileRecord
    >>> old = FileRecord(rel_path="a", kind=EntryKind.FILE, size=1, mtime_ns=1)
    >>> new = FileRecord(rel_path="a", kind=EntryKind.FILE, size=2, mtime_ns=2)
    >>> result = classify_pair(old, new, comparable=frozenset(), hashes_comparable=True)
    >>> result.category.value, result.changed
    ('modified', ('mtime_ns', 'size'))
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from .enums import Capability, DiffCategory, EntryKind, HashState, IncludeGroup
from .paths import parent_key, partial_owner

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .records import FileRecord

#: The record fields each capability governs.
CAPABILITY_FIELDS: Final[Mapping[Capability, tuple[str, ...]]] = MappingProxyType(
    {
        Capability.MODE: ("mode",),
        Capability.OWNER: ("uid", "gid", "owner", "group"),
        Capability.CTIME: ("ctime_ns",),
        Capability.FILE_ID: ("file_id",),
        Capability.NLINK: ("nlink",),
        Capability.WIN_ATTRIBUTES: ("win_attributes", "reparse_tag"),
        Capability.BIRTH_TIME: ("birth_ns",),
        Capability.ACL: ("acl_hash",),
        Capability.SIGNATURE: ("signature",),
    }
)

#: Metadata fields every root provides, compared on every pair.
ALWAYS_METADATA_FIELDS: Final = ("mtime_ns", "atime_ns", "error")

#: The changed field of an entry whose own name differs, which it can only do in case.
NAME_FIELD: Final = "name"

#: The fields a directory changes when the tool writes a file into it.
SELF_DIRECTORY_FIELDS: Final = frozenset({"mtime_ns", "ctime_ns", "atime_ns"})

#: A metadata change consisting of exactly this carries no information.
_NOISE_ONLY: Final = ("atime_ns",)


@dataclass(frozen=True, slots=True, kw_only=True)
class Classification:
    """The category of one difference and the fields that differ.

    Attributes:
        category: The diff category.
        changed: The names of the differing fields, sorted ascending.
        noise: True only for a metadata change of the access time alone.

    Example:
        >>> Classification(category=DiffCategory.ADDED, changed=(), noise=False).changed
        ()
    """

    category: DiffCategory
    changed: tuple[str, ...]
    noise: bool


def classify_pair(
    old: FileRecord | None,
    new: FileRecord | None,
    *,
    comparable: frozenset[Capability],
    hashes_comparable: bool,
) -> Classification | None:
    """Classify the records of one path in the old and the new snapshot.

    Args:
        old: The record in the old snapshot, None when the path is new.
        new: The record in the new snapshot, None when the path is gone.
        comparable: The capabilities both roots provide; other capability fields are ignored.
        hashes_comparable: Whether both snapshots hashed content with the same algorithm.

    Returns:
        The classification, or None when nothing comparable differs. When either side is an
        error placeholder the result is ``metadata`` with ``error`` changed, or None for two
        placeholders with the same error. A name of its own that differs adds ``name``, alone a
        ``metadata`` change.

    Raises:
        ValueError: Both records are None.

    Example:
        >>> from sysdelta.domain.enums import EntryKind
        >>> from sysdelta.domain.records import FileRecord
        >>> record = FileRecord(rel_path="a", kind=EntryKind.DIR, atime_ns=1)
        >>> later = FileRecord(rel_path="a", kind=EntryKind.DIR, atime_ns=2)
        >>> classify_pair(record, later, comparable=frozenset(), hashes_comparable=True).noise
        True
    """
    if old is None or new is None:
        return _one_sided(old, new)
    if _is_error_placeholder(old) or _is_error_placeholder(new):
        return _placeholder_classification(old, new)
    if old.kind != new.kind:
        return Classification(
            category=DiffCategory.TYPE_CHANGED, changed=("kind", *_name_fields(old, new)), noise=False
        )
    return _field_classification(old, new, comparable=comparable, hashes_comparable=hashes_comparable)


def _one_sided(old: FileRecord | None, new: FileRecord | None) -> Classification:
    """Classify a path present in one snapshot only; ``ValueError`` when it is in neither."""
    if old is None and new is None:
        msg = "cannot classify a pair whose both sides are missing"
        raise ValueError(msg)
    category = DiffCategory.ADDED if old is None else DiffCategory.DELETED
    return Classification(category=category, changed=(), noise=False)


def _field_classification(
    old: FileRecord, new: FileRecord, *, comparable: frozenset[Capability], hashes_comparable: bool
) -> Classification | None:
    """Classify two readable records of the same kind by the fields that differ."""
    content = _content_fields(old, new, hashes_comparable=hashes_comparable)
    metadata = _metadata_fields(old, new, comparable) + _name_fields(old, new)
    changed = tuple(sorted(content + metadata))
    if content:
        # An unknown mtime says nothing; two of them must not read as "unchanged".
        mtime_known_equal = old.mtime_ns is not None and old.mtime_ns == new.mtime_ns
        silent = mtime_known_equal and _can_be_one_file(old, new)
        category = DiffCategory.SILENT if silent else DiffCategory.MODIFIED
        return Classification(category=category, changed=changed, noise=False)
    if metadata:
        return Classification(category=DiffCategory.METADATA, changed=changed, noise=changed == _NOISE_ONLY)
    return None


def _own_name(record: FileRecord) -> bytes:
    """The last part of the entry's path, as bytes, so that a name that is not valid text compares too."""
    path = record.rel_path.encode() if record.name_key is None else bytes.fromhex(record.name_key)
    return path.rpartition(b"/")[2]


def _name_fields(old: FileRecord, new: FileRecord) -> tuple[str, ...]:
    """Return ``name`` when the entry's own name differs, not when only a folder above it does."""
    return () if _own_name(old) == _own_name(new) else (NAME_FIELD,)


def _can_be_one_file(old: FileRecord, new: FileRecord) -> bool:
    """Tell whether both records can describe one file.

    Two entries under one name are the same entry whatever their file ids say: a program that saves
    by replacing the file gives it a new one. Under names that differ, two known ids that differ
    show another file, which brought its own times.
    """
    if (old.rel_path, old.name_key) == (new.rel_path, new.name_key):
        return True
    return old.file_id is None or new.file_id is None or old.file_id == new.file_id


def _may_be_partial_file(record: FileRecord) -> bool:
    """Tell whether *record* can be a partial file: a regular file, or a placeholder of one that vanished."""
    return record.kind is EntryKind.FILE or _is_error_placeholder(record)


def _is_error_placeholder(record: FileRecord) -> bool:
    """Tell whether *record* is the row of an entry the walk could not stat.

    Such a row has kind ``other`` and an error and no other field. A readable entry whose
    content or listing failed keeps its real kind beside the error, so it is not one.
    """
    return record.kind is EntryKind.OTHER and record.error is not None


def _placeholder_classification(old: FileRecord, new: FileRecord) -> Classification | None:
    """Classify a pair at least one side of which is an error placeholder.

    Only the error and the name are compared: the placeholder's kind and every other field are
    unknown, not different. Two placeholders with the same error and name carry nothing that changed.
    """
    both_unread = _is_error_placeholder(old) and _is_error_placeholder(new)
    error = () if both_unread and old.error == new.error else ("error",)
    changed = error + _name_fields(old, new)
    return Classification(category=DiffCategory.METADATA, changed=changed, noise=False) if changed else None


def _content_fields(old: FileRecord, new: FileRecord, *, hashes_comparable: bool) -> tuple[str, ...]:
    """Return the content fields that differ between two records of the same kind."""
    differing: list[str] = []
    if old.kind is EntryKind.FILE and old.size != new.size:
        differing.append("size")
    both_hashed = old.hash_state is HashState.HASHED and new.hash_state is HashState.HASHED
    if hashes_comparable and both_hashed and old.content_hash != new.content_hash:
        differing.append("content_hash")
    if old.kind is EntryKind.SYMLINK and old.link_target != new.link_target:
        differing.append("link_target")
    return tuple(differing)


def _metadata_fields(old: FileRecord, new: FileRecord, comparable: frozenset[Capability]) -> tuple[str, ...]:
    """Return the metadata fields that differ, looking only at comparable capabilities."""
    names: list[str] = list(ALWAYS_METADATA_FIELDS)
    for capability in comparable:
        names.extend(CAPABILITY_FIELDS[capability])
    return tuple(name for name in names if getattr(old, name) != getattr(new, name))


def explains_as_self(
    *,
    abs_key: str,
    old: FileRecord | None,
    new: FileRecord | None,
    classification: Classification,
    self_keys: frozenset[str],
) -> bool:
    """Tell whether a difference is the tool's own footprint.

    A self path itself is always explained, and so is a partial file of one
    (``<self path>.<16 hex>.partial``, see :func:`~sysdelta.domain.paths.partial_owner`): a run
    that stopped leaves it beside its output, and a run still writing creates it there. The tool
    writes a partial file as a regular file, so an entry with such a name is one only when every
    side the row has is a regular file or an error placeholder (kind ``other`` with an error: a
    partial file that vanished while it was walked is stored that way). A directory, a symbolic
    link, a FIFO, a socket or a device with that name is not one, and neither is a row whose kind
    changed between the snapshots, since one of its sides is not a regular file. Its parent
    directory is explained only when nothing but its times changed, because writing a file into a
    directory changes exactly those.

    Args:
        abs_key: The entry's key (see :func:`~sysdelta.domain.paths.self_key`).
        old: The entry's record in the old snapshot, None when the path is new.
        new: The entry's record in the new snapshot, None when the path is gone.
        classification: The entry's classification.
        self_keys: The keys of the files the tool wrote, made by the same function.

    Returns:
        True when the difference is explained by the tool's own writes.

    Raises:
        ValueError: Both records are None.

    Example:
        >>> from sysdelta.domain.records import FileRecord
        >>> times = Classification(category=DiffCategory.METADATA, changed=("mtime_ns",), noise=False)
        >>> folder = FileRecord(rel_path="tmp", kind=EntryKind.DIR)
        >>> own = frozenset({"/tmp/o"})
        >>> explains_as_self(abs_key="/tmp", old=folder, new=folder, classification=times, self_keys=own)
        True
    """
    sides = tuple(record for record in (old, new) if record is not None)
    if not sides:
        msg = "cannot explain a pair whose both sides are missing"
        raise ValueError(msg)
    if abs_key in self_keys:
        return True
    if all(_may_be_partial_file(record) for record in sides) and partial_owner(abs_key) in self_keys:
        return True
    if sides[-1].kind is not EntryKind.DIR or classification.category is not DiffCategory.METADATA:
        return False
    if not set(classification.changed) <= SELF_DIRECTORY_FIELDS:
        return False
    return any(abs_key == parent_key(key) for key in self_keys)


def summarise(
    tally: Mapping[tuple[DiffCategory, bool, bool], int], *, include: frozenset[IncludeGroup]
) -> tuple[dict[DiffCategory, int], dict[IncludeGroup, int]]:
    """Count visible rows per category and hidden-group totals.

    Args:
        tally: Row counts keyed by ``(category, noise, volatile)``.
        include: The hidden-by-default groups the user asked to show.

    Returns:
        The visible count of every category in enum order, and the total of every include
        group in enum order. The group totals do not depend on *include*; a ``SELF`` row
        counts only toward ``SELF``.

    Example:
        >>> visible, hidden = summarise({(DiffCategory.SELF, False, False): 2}, include=frozenset())
        >>> visible[DiffCategory.SELF], hidden[IncludeGroup.SELF]
        (0, 2)
    """
    visible = dict.fromkeys(DiffCategory, 0)
    hidden = dict.fromkeys(IncludeGroup, 0)
    for (category, noise, volatile), count in tally.items():
        if _is_visible(category, noise=noise, volatile=volatile, include=include):
            visible[category] += count
        if category is DiffCategory.SELF:
            hidden[IncludeGroup.SELF] += count
            continue
        if noise:
            hidden[IncludeGroup.NOISE] += count
        if volatile:
            hidden[IncludeGroup.VOLATILE] += count
    return visible, hidden


def _is_visible(category: DiffCategory, *, noise: bool, volatile: bool, include: frozenset[IncludeGroup]) -> bool:
    """Tell whether a tally row is shown under *include*."""
    if category is DiffCategory.SELF and IncludeGroup.SELF not in include:
        return False
    if noise and IncludeGroup.NOISE not in include:
        return False
    return not (volatile and IncludeGroup.VOLATILE not in include)


__all__ = [
    "ALWAYS_METADATA_FIELDS",
    "CAPABILITY_FIELDS",
    "NAME_FIELD",
    "SELF_DIRECTORY_FIELDS",
    "Classification",
    "classify_pair",
    "explains_as_self",
    "summarise",
]
