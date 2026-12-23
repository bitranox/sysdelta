"""Diff classification of one entry pair, the self rule and the summary counts.

A pair of records for one path is classified into a :class:`~sysdelta.domain.enums.DiffCategory`
with the sorted names of the fields that differ. Only fields both roots can provide are
compared: the fields of a capability outside ``comparable`` are never looked at, so a field one
side cannot provide is never reported as a change. For the same reason an error placeholder (the
row of an entry the walk could not stat: kind ``other`` with an error and nothing else known) is
compared by its error alone, before its kind: the entry was not read, so neither its kind nor any
other field of it says anything.

The two records can carry two names that fold to one path: names that differ only in case, or a name
with an undecodable byte and one that spells out its escape (see :mod:`~sysdelta.domain.pairing`). The
entry whose own name changed has ``name`` among its changed fields; what lies below a renamed folder
moved with it and says nothing about that.

Example:
    >>> from sysdelta.domain.enums import EntryKind
    >>> from sysdelta.domain.records import FileRecord
    >>> old = FileRecord(rel_path="a", kind=EntryKind.FILE, size=1, mtime_ns=1)
    >>> new = FileRecord(rel_path="a", kind=EntryKind.FILE, size=2, mtime_ns=2)
    >>> def same_folder(old: FileRecord, new: FileRecord) -> bool:
    ...     return True
    >>> result = classify_pair(
    ...     old, new, comparable=frozenset(), hashes_comparable=True, same_folder=same_folder
    ... )
    >>> result.category.value, result.changed
    ('modified', ('mtime_ns', 'size'))
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from .enums import Capability, DiffCategory, EntryKind, HashState, IncludeGroup, OwnRole
from .paths import partial_owner
from .records import file_ids_differ, own_name, raw_path

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from .records import FileRecord, OwnEntry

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

#: The changed field of an entry whose own name differs: in case, or as an undecodable byte differs
#: from a name that spells out its escape.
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
    same_folder: Callable[[FileRecord, FileRecord], bool],
) -> Classification | None:
    """Classify the records of one path in the old and the new snapshot.

    Args:
        old: The record in the old snapshot, None when the path is new.
        new: The record in the new snapshot, None when the path is gone.
        comparable: The capabilities both roots provide; other capability fields are ignored.
        hashes_comparable: Whether both snapshots hashed content with the same algorithm.
        same_folder: Whether the two records lie in the same folder. A folder renamed in case is the
            same one; a folder deleted and made anew in another case is not
            (:meth:`~sysdelta.domain.pairing.RenamedFolders.same_folder`).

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
        >>> classify_pair(
        ...     record, later, comparable=frozenset(), hashes_comparable=True, same_folder=lambda old, new: True
        ... ).noise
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
    return _field_classification(
        old, new, comparable=comparable, hashes_comparable=hashes_comparable, same_folder=same_folder
    )


def _one_sided(old: FileRecord | None, new: FileRecord | None) -> Classification:
    """Classify a path present in one snapshot only; ``ValueError`` when it is in neither."""
    if old is None and new is None:
        msg = "cannot classify a pair whose both sides are missing"
        raise ValueError(msg)
    category = DiffCategory.ADDED if old is None else DiffCategory.DELETED
    return Classification(category=category, changed=(), noise=False)


def _field_classification(
    old: FileRecord,
    new: FileRecord,
    *,
    comparable: frozenset[Capability],
    hashes_comparable: bool,
    same_folder: Callable[[FileRecord, FileRecord], bool],
) -> Classification | None:
    """Classify two readable records of the same kind by the fields that differ."""
    content = _content_fields(old, new, hashes_comparable=hashes_comparable)
    metadata = _metadata_fields(old, new, comparable) + _name_fields(old, new)
    changed = tuple(sorted(content + metadata))
    if content:
        # An unknown mtime says nothing; two of them must not read as "unchanged".
        mtime_known_equal = old.mtime_ns is not None and old.mtime_ns == new.mtime_ns
        silent = mtime_known_equal and _can_be_one_file(old, new, same_folder)
        category = DiffCategory.SILENT if silent else DiffCategory.MODIFIED
        return Classification(category=category, changed=changed, noise=False)
    if metadata:
        return Classification(category=DiffCategory.METADATA, changed=changed, noise=changed == _NOISE_ONLY)
    return None


def _name_fields(old: FileRecord, new: FileRecord) -> tuple[str, ...]:
    """Return ``name`` when the entry's own name differs, not when only a folder above it does."""
    return () if own_name(old) == own_name(new) else (NAME_FIELD,)


def _can_be_one_file(old: FileRecord, new: FileRecord, same_folder: Callable[[FileRecord, FileRecord], bool]) -> bool:
    """Tell whether both records can describe one file.

    Two entries with the same name of their own in the same folder are one entry whatever their file
    ids say: a program that saves by replacing the file gives it a new one. A folder renamed in case
    is still the same folder; one replaced by another folder in another case is not. Everywhere else
    two known ids that differ show another file, which brought its own times: one under another name,
    or one in a folder that only resembles the first.
    """
    if not file_ids_differ(old, new):
        return True
    return own_name(old) == own_name(new) and same_folder(old, new)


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


@dataclass(frozen=True, slots=True, kw_only=True)
class OwnNames:
    """The exact names under which one root holds sysdelta's own files, and the folders they lie in.

    There are two sources. A run records its output as an own entry of the root that holds it, under
    the raw bytes of its name (:func:`~sysdelta.domain.records.raw_path`) and under the spelling the
    filesystem lists. It cannot do so for a folder it did not scan, by whatever cause; there the full
    path of the output, which every snapshot stores, still names the file.

    Names are compared as they are, also on a root that ignores case: a user's ``OUT.sdsnap`` beside
    the output ``out.sdsnap`` is another file.

    Attributes:
        files: The outputs recorded as own entries.
        folders: The folders recorded as holding them.
        old_paths: The outputs known by their full path, relative to the root of the old snapshot.
        new_paths: The same, relative to the root of the new one; one label can name two folders.

    Example:
        >>> from sysdelta.domain.records import FileRecord, OwnEntry
        >>> own = OwnNames.of([OwnEntry(rel_path="out.sdsnap", role=OwnRole.FILE)])
        >>> own.has_files(None, FileRecord(rel_path="out.sdsnap", kind=EntryKind.FILE))
        True
        >>> own.has_files(None, FileRecord(rel_path="OUT.sdsnap", kind=EntryKind.FILE))
        False
    """

    files: frozenset[bytes] = frozenset()
    folders: frozenset[bytes] = frozenset()
    old_paths: frozenset[str] = frozenset()
    new_paths: frozenset[str] = frozenset()

    @classmethod
    def of(
        cls, entries: Iterable[OwnEntry], *, old_paths: Iterable[str] = (), new_paths: Iterable[str] = ()
    ) -> OwnNames:
        """Collect the names of *entries* and the relative paths, which are a handful per root."""
        names: dict[OwnRole, set[bytes]] = {role: set() for role in OwnRole}
        for entry in entries:
            names[entry.role].add(raw_path(entry))
        return cls(
            files=frozenset(names[OwnRole.FILE]),
            folders=frozenset(names[OwnRole.FOLDER]),
            old_paths=frozenset(old_paths),
            new_paths=frozenset(new_paths),
        )

    def has_files(self, old: FileRecord | None, new: FileRecord | None) -> bool:
        """Tell whether every side an entry has is an output, or a partial file a run left beside one.

        This is the one answer to "is it sysdelta's own file", for the pairing and for the grouping.
        An output known by its full path is a regular file, or a placeholder of one that vanished.

        A run that stopped leaves ``<output>.<16 hex>.partial`` (see
        :func:`~sysdelta.domain.paths.partial_owner`), and a run still writing has one. sysdelta
        writes it as a regular file, so a directory, a link, a FIFO, a socket or a device with such
        a name is someone else's; a partial file that vanished while it was walked is stored as an
        error placeholder and counts.
        """
        return (old is None or self._has_file(old, self.old_paths)) and (
            new is None or self._has_file(new, self.new_paths)
        )

    def _has_file(self, record: FileRecord, paths: frozenset[str]) -> bool:
        name = raw_path(record)
        if name in self.files:
            return True
        if not _may_be_partial_file(record):
            return False
        # latin-1 maps every byte to one character and back, so the raw name survives the text rule.
        output = partial_owner(name.decode("latin-1"))
        if output is not None and output.encode("latin-1") in self.files:
            return True
        # A name that is not valid text equals none of the paths: they hold no escape of a byte.
        return record.rel_path in paths or partial_owner(record.rel_path) in paths

    def has_folder(self, old: FileRecord | None, new: FileRecord | None) -> bool:
        """Tell whether an entry is a folder that holds an output.

        By full path the new side decides: what a write did to a folder is seen by the later snapshot.
        """
        sides = [record for record in (old, new) if record is not None]
        if any(record.kind is not EntryKind.DIR for record in sides):
            return False
        if new is not None and any(new.rel_path == _folder_of(path) for path in self.new_paths):
            return True
        return all(raw_path(record) in self.folders for record in sides)


def _folder_of(rel_path: str) -> str:
    """The relative path of the folder holding *rel_path*; ``"."`` for the root itself."""
    return rel_path.rpartition("/")[0] or "."


def explains_as_self(
    *, old: FileRecord | None, new: FileRecord | None, classification: Classification, own: OwnNames
) -> bool:
    """Tell whether a difference is sysdelta's own footprint.

    It is when every side the row has is one of its own files or a leftover partial file of one.
    A folder holding such a file is explained only when nothing but its times changed, because
    writing a file into a folder changes exactly those.

    Args:
        old: The entry's record in the old snapshot, None when the entry is new.
        new: The entry's record in the new snapshot, None when the entry is gone.
        classification: The entry's classification.
        own: The own names of this root, of both snapshots together: the first snapshot's output
            is a file the second one finds. The pairing must use the same ones.

    Returns:
        True when the difference is explained by sysdelta's own writes.

    Raises:
        ValueError: Both records are None.

    Example:
        >>> from sysdelta.domain.records import FileRecord
        >>> times = Classification(category=DiffCategory.METADATA, changed=("mtime_ns",), noise=False)
        >>> folder = FileRecord(rel_path="out", kind=EntryKind.DIR)
        >>> explains_as_self(old=folder, new=folder, classification=times, own=OwnNames(folders=frozenset({b"out"})))
        True
    """
    if old is None and new is None:
        msg = "cannot explain a pair whose both sides are missing"
        raise ValueError(msg)
    if own.has_files(old, new):
        return True
    only_times = classification.category is DiffCategory.METADATA and SELF_DIRECTORY_FIELDS.issuperset(
        classification.changed
    )
    return only_times and own.has_folder(old, new)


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
    "OwnNames",
    "classify_pair",
    "explains_as_self",
    "summarise",
]
