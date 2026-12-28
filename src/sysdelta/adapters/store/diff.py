"""The ``.sddiff`` store: compare two snapshots and write every difference into one SQLite file.

Both snapshots are read on their own read-only connection and never modified. Roots are paired
by label; the entries of a paired root are paired by :func:`~sysdelta.domain.pairing.pair_entries`
from two streams in ascending key order, so nothing is joined in SQL and memory holds two rows of
each side, the renamed folders the current row can lie below and one batch of output rows, whatever
the size of the snapshots. Several rows of one root
can share a ``match_key``: names that differ only in case are entries of their own.

The diff is written to a partial file of its own (see
:func:`~sysdelta.adapters.store.connection.create_partial`) and renamed onto ``<output>`` only
when complete; on any failure that partial file is removed, so the output name never holds a
half-written diff and another run writing the same output is never disturbed.

Example:
    >>> hex(DIFF_APPLICATION_ID)
    '0x53444431'
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import chain
from typing import TYPE_CHECKING, Final

from ...application.models import DiffResult, DiffRootSummary, Notice
from ...application.registry import BATCH_DATA_MAX_BYTES
from ...domain.classify import OwnNames, classify_pair, explains_as_self
from ...domain.enums import DiffCategory, EntrySetOption, HashOption, NoticeCode, SourceKind
from ...domain.errors import RootMismatchError
from ...domain.pairing import RenamedFolders, pair_entries
from ...domain.paths import display_path, is_filesystem_root, path_below_root, safe_text
from ...domain.records import differing_entry_set_options, differing_hash_options, fits_signed_64, hashes_comparable
from ...domain.registry import full_key_path
from ...domain.registry_changes import registry_changes
from ...domain.volatile import is_volatile
from .connection import bindable, create_store, prepare_output, refuse_output_among, store_error, write_via_partial
from .registry_cells import registry_cells
from .snapshot import open_snapshot

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator
    from pathlib import Path

    from ...application.models import DiffRequest, StoredRoot
    from ...domain.enums import Capability
    from ...domain.pairing import EntryPair
    from ...domain.records import FileRecord, OwnEntry, RootInfo, SnapshotMeta, SnapshotOptions
    from ...domain.registry_changes import RegistryChange, RegistryRow
    from .registry_cells import RegistryCells
    from .snapshot import SnapshotReader

#: ``PRAGMA application_id`` of a diff store: ASCII ``SDD1``.
DIFF_APPLICATION_ID: Final = 1396982833
#: ``PRAGMA user_version`` of the schema this release writes.
DIFF_SCHEMA_VERSION: Final = 4

_FORMAT_NAME: Final = "sddiff"
#: Appended last (never sorted in) to ``not_comparable`` when content hashes cannot be compared.
_CONTENT_HASH: Final = "content_hash"

_SCHEMA: Final = """
PRAGMA application_id = 1396982833;
PRAGMA user_version = 4;

CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;

CREATE TABLE roots (
    label TEXT PRIMARY KEY,
    old_os_path TEXT,
    new_os_path TEXT,
    case_insensitive INTEGER NOT NULL,
    not_comparable TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE changes (
    change_id INTEGER PRIMARY KEY,
    root TEXT NOT NULL REFERENCES roots(label),
    match_key TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    old_rel_path TEXT,
    path TEXT NOT NULL,
    category TEXT NOT NULL,
    noise INTEGER NOT NULL,
    volatile INTEGER NOT NULL,
    changed TEXT NOT NULL,
    old_kind TEXT,
    new_kind TEXT,
    old_size INTEGER,
    new_size INTEGER,
    old_mtime_ns INTEGER,
    new_mtime_ns INTEGER,
    old_hash TEXT,
    new_hash TEXT,
    value_name TEXT,
    old_value_name TEXT,
    old_type TEXT,
    new_type TEXT,
    old_data TEXT,
    new_data TEXT
);

CREATE INDEX changes_category ON changes (category);
CREATE INDEX changes_match_key ON changes (root, match_key);
"""

_INSERT_META: Final = "INSERT INTO meta (key, value) VALUES (?, ?)"
_INSERT_ROOT: Final = (
    "INSERT INTO roots (label, old_os_path, new_os_path, case_insensitive, not_comparable) VALUES (?, ?, ?, ?, ?)"
)
_INSERT_CHANGE: Final = (
    "INSERT INTO changes (root, match_key, rel_path, old_rel_path, path, category, noise, volatile, changed, "
    "old_kind, new_kind, old_size, new_size, old_mtime_ns, new_mtime_ns, old_hash, new_hash, "
    "value_name, old_value_name, old_type, new_type, old_data, new_data) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)

#: The registry columns of a row that describes a filesystem entry.
_NO_VALUE_CELLS: Final = (None, None, None, None, None, None)

_TallyKey = tuple[DiffCategory, bool, bool]


@dataclass(frozen=True, slots=True, kw_only=True)
class _RootPair:
    """One root label of the diff with what the rows of its entries are compared and keyed by."""

    label: str
    old: StoredRoot | None
    new: StoredRoot | None
    case_insensitive: bool
    comparable: frozenset[Capability]
    hashes_comparable: bool
    not_comparable: tuple[str, ...]
    own: OwnNames

    @property
    def paired(self) -> bool:
        return self.old is not None and self.new is not None

    @property
    def is_registry(self) -> bool:
        return any(root is not None and root.info.source_kind.is_registry for root in (self.old, self.new))


@dataclass(frozen=True, slots=True, kw_only=True)
class _Change:
    """One output row: its bound values, the tally key it counts toward and the length of its value data."""

    values: tuple[object, ...]
    key: _TallyKey
    data_length: int = 0


def _json_text(value: object) -> str:
    """JSON as stored in a column: sorted keys, ASCII only."""
    return json.dumps(value, sort_keys=True, ensure_ascii=True)


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _snapshot_ref(path: Path, meta: SnapshotMeta) -> str:
    """The ``old_snapshot`` / ``new_snapshot`` meta value of one input."""
    return _json_text(
        {
            "path": safe_text(str(path)),
            "host": safe_text(meta.host),
            "started_utc": safe_text(meta.started_utc),
            "finished_utc": safe_text(meta.finished_utc),
            "hash_algorithm": meta.hash_algorithm.value,
            "tool_version": safe_text(meta.tool_version),
        }
    )


def _meta_rows(
    request: DiffRequest, old: SnapshotMeta, new: SnapshotMeta, self_paths: tuple[str, ...]
) -> list[tuple[str, object]]:
    return [
        ("format", _FORMAT_NAME),
        ("schema_version", str(DIFF_SCHEMA_VERSION)),
        ("tool_version", bindable(request.tool_version)),
        ("created_utc", _utc_now()),
        ("old_snapshot", _snapshot_ref(request.old, old)),
        ("new_snapshot", _snapshot_ref(request.new, new)),
        ("self_paths", _json_text([safe_text(path) for path in self_paths])),
    ]


def _mismatch(label: str) -> RootMismatchError:
    return RootMismatchError(
        f"root {label} was captured case-insensitive in one snapshot and case-sensitive in the other; "
        "take both snapshots with the same --ignore-case or --no-ignore-case"
    )


def _kind_mismatch(label: str) -> RootMismatchError:
    return RootMismatchError(
        f"root {label} holds files in one snapshot and a registry hive in the other; give each root its own label"
    )


def _pair_root(
    label: str, old: StoredRoot | None, new: StoredRoot | None, *, own: OwnNames, hashes_comparable: bool
) -> _RootPair:
    """Describe one label; a label held with two case settings is refused."""
    if old is not None and new is not None:
        if old.info.source_kind.is_registry != new.info.source_kind.is_registry:
            raise _kind_mismatch(label)
        if old.info.case_insensitive != new.info.case_insensitive:
            raise _mismatch(label)
    present = new if new is not None else old
    case_insensitive = present is not None and present.info.case_insensitive
    comparable: frozenset[Capability] = frozenset()
    not_comparable: tuple[str, ...] = ()
    if old is not None and new is not None:
        comparable = old.info.capabilities & new.info.capabilities
        one_sided = old.info.capabilities ^ new.info.capabilities
        not_comparable = tuple(sorted(capability.value for capability in one_sided))
        if not hashes_comparable and not old.info.source_kind.is_registry:
            not_comparable += (_CONTENT_HASH,)
    return _RootPair(
        label=label,
        old=old,
        new=new,
        case_insensitive=case_insensitive,
        comparable=comparable,
        hashes_comparable=hashes_comparable,
        not_comparable=not_comparable,
        own=own,
    )


def _own_entries(reader: SnapshotReader, root: StoredRoot | None) -> Iterator[OwnEntry]:
    """What one snapshot recorded as sysdelta's own in a root label; nothing where it lacks the label."""
    if root is not None:
        yield from reader.own_entries(root.root_id)


def _paths_below(root: StoredRoot | None, self_paths: tuple[str, ...]) -> Iterator[str]:
    """The relative paths at which one side of a root label holds *self_paths*."""
    if root is not None:
        for path in self_paths:
            rel_path = path_below_root(root.info.os_path, path)
            if rel_path is not None:
                yield rel_path


def _pair_roots(
    old: SnapshotReader, new: SnapshotReader, *, self_paths: tuple[str, ...], hashes_comparable: bool
) -> tuple[_RootPair, ...]:
    """Every label of either snapshot in ascending order, each paired with its two sides."""
    old_roots = {root.info.label: root for root in old.roots()}
    new_roots = {root.info.label: root for root in new.roots()}
    pairs: list[_RootPair] = []
    for label in sorted(old_roots.keys() | new_roots.keys()):
        old_root, new_root = old_roots.get(label), new_roots.get(label)
        own = OwnNames.of(
            chain(_own_entries(old, old_root), _own_entries(new, new_root)),
            old_paths=_paths_below(old_root, self_paths),
            new_paths=_paths_below(new_root, self_paths),
        )
        pairs.append(_pair_root(label, old_root, new_root, own=own, hashes_comparable=hashes_comparable))
    return tuple(pairs)


def _unpaired_notice(pair: _RootPair) -> Notice:
    side, category = ("old", DiffCategory.DELETED) if pair.new is None else ("new", DiffCategory.ADDED)
    message = f"root {pair.label} exists only in the {side} snapshot; all its entries are reported as {category.value}"
    return Notice(code=NoticeCode.UNPAIRED_ROOT, message=message)


def _registry_errors_notices(pairs: tuple[_RootPair, ...]) -> tuple[Notice, ...]:
    """One ``REGISTRY_UNREAD`` notice per snapshot holding keys it could not read whole, the old one first."""
    sides = (
        ("old", sum(pair.old.errors for pair in pairs if pair.old is not None and pair.is_registry)),
        ("new", sum(pair.new.errors for pair in pairs if pair.new is not None and pair.is_registry)),
    )
    return tuple(
        Notice(
            code=NoticeCode.REGISTRY_UNREAD,
            message=(
                f"the {side} snapshot could not read {errors} of its registry keys whole (see its error column); "
                "what that snapshot could have lost with such a key is unknown and not reported"
            ),
        )
        for side, errors in sides
        if errors
    )


def _entry_errors_notices(pairs: tuple[_RootPair, ...]) -> tuple[Notice, ...]:
    """One ``ENTRY_ERRORS`` notice per snapshot holding entries it could not read, the old one first.

    ``snap`` warns of those entries when it runs; repeating it here tells the reader of the diff
    that some rows come from a read error rather than a change on disk.
    """
    sides = (
        ("old", DiffCategory.ADDED, sum(p.old.errors for p in pairs if p.old is not None and not p.is_registry)),
        ("new", DiffCategory.DELETED, sum(p.new.errors for p in pairs if p.new is not None and not p.is_registry)),
    )
    return tuple(
        Notice(
            code=NoticeCode.ENTRY_ERRORS,
            message=(
                f"the {side} snapshot recorded read errors for {errors} of its entries (see its error column); "
                f"the entries below a directory it could not list are reported as {category.value}"
            ),
        )
        for side, category, errors in sides
        if errors
    )


def _option_message(option: EntrySetOption, old: SnapshotOptions) -> str:
    """What a difference in *option* does to the diff, in words."""
    match option:
        case EntrySetOption.ONE_FILE_SYSTEM:
            # The side that stayed on its filesystem lacks the entries below each mount point.
            stayed, descended = ("old", "new") if old.one_file_system else ("new", "old")
            category = DiffCategory.ADDED if old.one_file_system else DiffCategory.DELETED
            return (
                f"the {stayed} snapshot did not descend into directories on another filesystem and the "
                f"{descended} one did; the entries below such a directory are reported as {category.value}"
            )
        case EntrySetOption.EXCLUDES:
            return (
                "the snapshots were taken with different exclude rules; an entry one rule set leaves out and "
                "the other records is reported as added or deleted"
            )


def _hash_value_text(option: HashOption, meta: SnapshotMeta) -> str:
    """The value of the hash setting *option* in *meta*, as the notice names it."""
    match option:
        case HashOption.HASH_ALGORITHM:
            return meta.hash_algorithm.value
        case HashOption.MAX_HASH_SIZE:
            limit = meta.options.max_hash_size
            return "none" if limit is None else f"{limit} bytes"


def _hash_option_message(option: HashOption, old: SnapshotMeta, new: SnapshotMeta) -> str:
    """What a difference in the hash setting *option* does to the diff, in words."""
    values = f"(old: {_hash_value_text(option, old)}, new: {_hash_value_text(option, new)})"
    match option:
        case HashOption.HASH_ALGORITHM:
            return (
                f"the snapshots hashed file content with different algorithms {values}; content is not "
                "compared, so a content change may be missed or show only as metadata"
            )
        case HashOption.MAX_HASH_SIZE:
            return (
                f"the snapshots were taken with a different hash size limit {values}; a file one of them "
                "hashed and the other did not is not compared by content, so a content change may be missed "
                "or show only as metadata"
            )


def _options_notices(old: SnapshotMeta, new: SnapshotMeta) -> tuple[Notice, ...]:
    """One ``OPTIONS_DIFFER`` notice per differing option, ``EntrySetOption`` order then ``HashOption``."""
    entry_set = tuple(
        Notice(code=NoticeCode.OPTIONS_DIFFER, message=_option_message(option, old.options))
        for option in differing_entry_set_options(old.options, new.options)
    )
    hashing = tuple(
        Notice(code=NoticeCode.OPTIONS_DIFFER, message=_hash_option_message(option, old, new))
        for option in differing_hash_options(old, new)
    )
    return entry_set + hashing


def _root_values(pair: _RootPair) -> tuple[object, ...]:
    old_path = None if pair.old is None else pair.old.info.os_path
    new_path = None if pair.new is None else pair.new.info.os_path
    values = (pair.label, old_path, new_path, int(pair.case_insensitive), _json_text(list(pair.not_comparable)))
    return tuple(bindable(value) for value in values)


_Entry = tuple[str, "FileRecord"]


def _side_rows(reader: SnapshotReader, root: StoredRoot | None) -> Generator[_Entry]:
    """The entries of one side of a root label; none for the side that lacks the label."""
    if root is not None:
        yield from reader.root_files(root.root_id)


def _present(pair: _RootPair, old: FileRecord | None, new: FileRecord | None) -> tuple[FileRecord, RootInfo]:
    """The record and root of the side that has the entry: the new one, else the old one."""
    if new is not None and pair.new is not None:
        return new, pair.new.info
    if old is not None and pair.old is not None:
        return old, pair.old.info
    msg = f"root {pair.label}: an entry present in neither snapshot"  # pragma: no cover - the merge never yields one
    raise ValueError(msg)  # pragma: no cover - the merge never yields one


def _old_rel_path(old: FileRecord | None, new: FileRecord | None) -> str | None:
    """The path the entry had in the old snapshot when it differs from the row's; None otherwise."""
    return None if old is None or new is None or old.rel_path == new.rel_path else old.rel_path


def _side_values(record: FileRecord | None) -> tuple[object, object, object, object]:
    """``(kind, size, mtime_ns, content_hash)`` of one side; all None for a missing side.

    The mtime is None when it lies outside the signed 64-bit range of its column: the column only
    shows the value, the classification compared the exact one (``changed`` names it), and the
    snapshots keep it.
    """
    if record is None:
        return None, None, None, None
    return record.kind.value, record.size, _column_int(record.mtime_ns), record.content_hash


def _column_int(value: int | None) -> int | None:
    """*value* where its 64-bit column can hold it, else None."""
    return value if value is None or fits_signed_64(value) else None


def _change(pair: _RootPair, entry: EntryPair[FileRecord], renamed: RenamedFolders) -> _Change | None:
    """The output row of one entry pair, or None when nothing comparable differs."""
    key, old, new = entry
    classification = classify_pair(
        old,
        new,
        comparable=pair.comparable,
        hashes_comparable=pair.hashes_comparable,
        same_folder=renamed.same_folder,
    )
    if classification is None:
        return None
    record, root = _present(pair, old, new)
    path = display_path(root.os_path, record.rel_path)
    volatile = is_volatile(record.rel_path, root_is_fs_root=is_filesystem_root(root.os_path))
    is_self = explains_as_self(old=old, new=new, classification=classification, own=pair.own)
    category = DiffCategory.SELF if is_self else classification.category
    old_kind, old_size, old_mtime, old_hash = _side_values(old)
    new_kind, new_size, new_mtime, new_hash = _side_values(new)
    values = (
        pair.label,
        key,
        record.rel_path,
        _old_rel_path(old, new),
        path,
        category.value,
        int(classification.noise),
        int(volatile),
        _json_text(list(classification.changed)),
        old_kind,
        new_kind,
        old_size,
        new_size,
        old_mtime,
        new_mtime,
        old_hash,
        new_hash,
        *_NO_VALUE_CELLS,
    )
    return _Change(values=tuple(bindable(value) for value in values), key=(category, classification.noise, volatile))


def _registry_change(pair: _RootPair, change: RegistryChange) -> _Change:
    """The output row of one difference between two registry keys or values."""
    present = change.new or change.old
    if present is None:  # pragma: no cover - a comparison never yields a pair without a side
        msg = f"root {pair.label}: an entry present in neither snapshot"
        raise ValueError(msg)
    old, new = (None if row is None else registry_cells(row) for row in (change.old, change.new))
    classification = change.classification
    value_name = registry_cells(present).value_name
    values = (
        pair.label,
        change.match_key,
        present.path,
        None if change.old is None or change.old.path == present.path else change.old.path,
        full_key_path(pair.label, present.path),
        classification.category.value,
        int(classification.noise),
        0,
        _json_text(list(classification.changed)),
        *_side_by_side(old, new, lambda cells: cells.kind.value),
        *_side_by_side(old, new, lambda cells: cells.size),
        *_side_by_side(old, new, lambda cells: _column_int(cells.mtime_ns)),
        *_side_by_side(old, new, lambda cells: cells.data_hash),
        value_name,
        None if old is None or old.value_name == value_name else old.value_name,
        *_side_by_side(old, new, lambda cells: cells.value_type),
        *_side_by_side(old, new, lambda cells: cells.data),
    )
    key = (classification.category, classification.noise, False)
    data_length = sum(len(cells.data or "") for cells in (old, new) if cells is not None)
    return _Change(values=tuple(bindable(value) for value in values), key=key, data_length=data_length)


def _side_by_side(
    old: RegistryCells | None, new: RegistryCells | None, cell: Callable[[RegistryCells], object]
) -> tuple[object, object]:
    """One cell of both sides, None for a missing side."""
    return None if old is None else cell(old), None if new is None else cell(new)


def _registry_side(reader: SnapshotReader, root: StoredRoot | None) -> Generator[RegistryRow]:
    """The keys and values of one side of a root label; none for the side that lacks the label."""
    if root is not None:
        yield from reader.registry_rows(root.root_id)


def _own_programs(pair: _RootPair, old: SnapshotMeta, new: SnapshotMeta) -> frozenset[str]:
    """The programs whose traces a root can hold: none unless both sides are the running registry of one machine.

    A hive file, or the registry of another machine, was not written by the runs that took the snapshots.
    """
    running = all(root is not None and root.info.source_kind is SourceKind.REGISTRY for root in (pair.old, pair.new))
    if not running or old.host != new.host:
        return frozenset()
    return frozenset((*old.self_programs, *new.self_programs))


def _registry_changes(pair: _RootPair, old: SnapshotReader, new: SnapshotReader) -> Iterator[_Change]:
    """The rows of one registry root in ascending ``match_key`` order."""
    old_rows, new_rows = _registry_side(old, pair.old), _registry_side(new, pair.new)
    own_programs = _own_programs(pair, old.meta, new.meta)
    try:
        for change in registry_changes(old_rows, new_rows, root=pair.label, own_programs=own_programs):
            yield _registry_change(pair, change)
    finally:
        old_rows.close()
        new_rows.close()


def _root_changes(pair: _RootPair, old: SnapshotReader, new: SnapshotReader) -> Iterator[_Change]:
    """The rows of one root label in ascending ``match_key`` order."""
    old_rows = _side_rows(old, pair.old)
    new_rows = _side_rows(new, pair.new)
    renamed = RenamedFolders()
    try:
        for entry in pair_entries(old_rows, new_rows, is_own=pair.own.has_files):
            renamed.note(entry)
            change = _change(pair, entry, renamed)
            if change is not None:
                yield change
    finally:
        # When one side fails mid-stream the other is still suspended on its cursor; close it
        # now, while its connection is open, instead of when the garbage collector finds it.
        old_rows.close()
        new_rows.close()


class _Batch:
    """Collects output rows and inserts them every ``size`` rows, or sooner when they hold much value data."""

    def __init__(self, connection: sqlite3.Connection, size: int) -> None:
        self._connection = connection
        self._size = size
        self._rows: list[tuple[object, ...]] = []
        self._data_length = 0
        self.tally: dict[_TallyKey, int] = {}

    def add(self, change: _Change) -> None:
        self._rows.append(change.values)
        self.tally[change.key] = self.tally.get(change.key, 0) + 1
        self._data_length += change.data_length
        if len(self._rows) >= self._size or self._data_length >= BATCH_DATA_MAX_BYTES:
            self.flush()

    def flush(self) -> None:
        if self._rows:
            self._connection.executemany(_INSERT_CHANGE, self._rows)
            self._rows.clear()
            self._data_length = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class _Inputs:
    """The two open snapshots and what the whole diff derives from their metadata."""

    old: SnapshotReader
    new: SnapshotReader
    pairs: tuple[_RootPair, ...]
    self_paths: tuple[str, ...]


def _write(connection: sqlite3.Connection, request: DiffRequest, inputs: _Inputs) -> dict[_TallyKey, int]:
    """Write meta, roots and every change row; return the tally."""
    connection.executemany(_INSERT_META, _meta_rows(request, inputs.old.meta, inputs.new.meta, inputs.self_paths))
    connection.executemany(_INSERT_ROOT, [_root_values(pair) for pair in inputs.pairs])
    batch = _Batch(connection, request.batch_rows)
    for pair in inputs.pairs:
        compare = _registry_changes if pair.is_registry else _root_changes
        for change in compare(pair, inputs.old, inputs.new):
            batch.add(change)
    batch.flush()
    connection.commit()
    return batch.tally


def _write_output(request: DiffRequest, inputs: _Inputs) -> dict[_TallyKey, int]:
    """Write the diff to its own partial file and rename it onto the output; nothing is left on failure."""
    target = prepare_output(request.output, force=request.force)

    def write(partial: Path) -> dict[_TallyKey, int]:
        connection = create_store(partial, _SCHEMA)
        try:
            return _write(connection, request, inputs)
        except sqlite3.Error as exc:
            raise store_error(exc, partial) from exc
        finally:
            connection.close()

    return write_via_partial(target, write, what="diff")


def diff_snapshots(request: DiffRequest) -> DiffResult:
    """Compare the snapshots ``request.old`` and ``request.new`` and write the diff to ``request.output``.

    Args:
        request: The two absolute input paths, the absolute output path and the write settings.

    Returns:
        The output path, the row count, the tally per ``(category, noise, volatile)``, one
        summary per root label in ascending order, and the notices: first one ``OPTIONS_DIFFER``
        notice per option that changes the entry set and differs between the snapshots, in
        :class:`~sysdelta.domain.enums.EntrySetOption` order (see
        :func:`~sysdelta.domain.records.differing_entry_set_options`), then one per hash setting
        that keeps files from a content compare, in :class:`~sysdelta.domain.enums.HashOption`
        order (see :func:`~sysdelta.domain.records.differing_hash_options`), then one ``UNPAIRED_ROOT``
        notice per label present in one snapshot only, in ascending label order, then one
        ``ENTRY_ERRORS`` notice per snapshot that recorded entries it could not read, old before new,
        then ``REGISTRY_UNREAD`` likewise for registry keys.

    Raises:
        StoreFormatError: An input is not a snapshot store (a diff file included) or holds an
            invalid row.
        SchemaVersionError: An input's schema version is not supported.
        RootMismatchError: A label is held case-insensitive in one snapshot and case-sensitive
            in the other, or holds files in one and a registry hive in the other.
        OutputExistsError: The output exists and ``request.force`` is not set.
        StoreAccessError: An input cannot be read, or the output is a directory, not a regular
            file, one of the inputs, or cannot be written.
    """
    with open_snapshot(request.old) as old, open_snapshot(request.new) as new:
        self_paths = tuple(sorted(set(old.meta.self_paths) | set(new.meta.self_paths)))
        pairs = _pair_roots(old, new, self_paths=self_paths, hashes_comparable=hashes_comparable(old.meta, new.meta))
        refuse_output_among(request.output, (request.old, request.new), message="the output path is one of the inputs")
        tally = _write_output(request, _Inputs(old=old, new=new, pairs=pairs, self_paths=self_paths))
        options_notices = _options_notices(old.meta, new.meta)
    return DiffResult(
        output=request.output,
        changes=sum(tally.values()),
        tally=tally,
        roots=tuple(
            DiffRootSummary(label=pair.label, paired=pair.paired, not_comparable=pair.not_comparable) for pair in pairs
        ),
        notices=(
            options_notices
            + tuple(_unpaired_notice(pair) for pair in pairs if not pair.paired)
            + _entry_errors_notices(pairs)
            + _registry_errors_notices(pairs)
        ),
    )


__all__ = ["DIFF_APPLICATION_ID", "DIFF_SCHEMA_VERSION", "diff_snapshots"]
