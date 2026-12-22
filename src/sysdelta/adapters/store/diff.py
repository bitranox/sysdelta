"""The ``.sddiff`` store: compare two snapshots and write every difference into one SQLite file.

Both snapshots are read on their own read-only connection and never modified. Roots are paired
by label; the entries of a paired root are paired by their stored ``match_key`` in one merge of
two streams, each in ascending key order, so nothing is joined in SQL and memory holds one row
of each side and one batch of output rows, whatever the size of the snapshots.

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
from typing import TYPE_CHECKING, Final

from ...application.models import DiffResult, DiffRootSummary, Notice
from ...domain.classify import classify_pair, explains_as_self
from ...domain.enums import DiffCategory, EntrySetOption, HashOption, NoticeCode
from ...domain.errors import RootMismatchError
from ...domain.paths import display_path, is_filesystem_root, safe_text, self_key
from ...domain.records import differing_entry_set_options, differing_hash_options, fits_signed_64, hashes_comparable
from ...domain.volatile import is_volatile
from .connection import bindable, create_store, prepare_output, refuse_output_among, store_error, write_via_partial
from .snapshot import open_snapshot

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator
    from pathlib import Path

    from ...application.models import DiffRequest, StoredRoot
    from ...domain.classify import Classification
    from ...domain.enums import Capability
    from ...domain.records import FileRecord, RootInfo, SnapshotMeta, SnapshotOptions
    from .snapshot import SnapshotReader

#: ``PRAGMA application_id`` of a diff store: ASCII ``SDD1``.
DIFF_APPLICATION_ID: Final = 1396982833
#: ``PRAGMA user_version`` of the schema this release writes.
DIFF_SCHEMA_VERSION: Final = 1

_FORMAT_NAME: Final = "sddiff"
#: Appended last (never sorted in) to ``not_comparable`` when content hashes cannot be compared.
_CONTENT_HASH: Final = "content_hash"

_SCHEMA: Final = """
PRAGMA application_id = 1396982833;
PRAGMA user_version = 1;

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
    UNIQUE (root, match_key)
);

CREATE INDEX changes_category ON changes (category);
"""

_INSERT_META: Final = "INSERT INTO meta (key, value) VALUES (?, ?)"
_INSERT_ROOT: Final = (
    "INSERT INTO roots (label, old_os_path, new_os_path, case_insensitive, not_comparable) VALUES (?, ?, ?, ?, ?)"
)
_INSERT_CHANGE: Final = (
    "INSERT INTO changes (root, match_key, rel_path, path, category, noise, volatile, changed, old_kind, "
    "new_kind, old_size, new_size, old_mtime_ns, new_mtime_ns, old_hash, new_hash) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)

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
    self_keys: frozenset[str]

    @property
    def paired(self) -> bool:
        return self.old is not None and self.new is not None


@dataclass(frozen=True, slots=True, kw_only=True)
class _Change:
    """One output row: its bound values and the tally key it counts toward."""

    values: tuple[object, ...]
    key: _TallyKey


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


def _pair_root(
    label: str, old: StoredRoot | None, new: StoredRoot | None, *, self_paths: tuple[str, ...], hashes_comparable: bool
) -> _RootPair:
    """Describe one label; a label held with two case settings is refused."""
    if old is not None and new is not None and old.info.case_insensitive != new.info.case_insensitive:
        raise _mismatch(label)
    present = new if new is not None else old
    case_insensitive = present is not None and present.info.case_insensitive
    comparable: frozenset[Capability] = frozenset()
    not_comparable: tuple[str, ...] = ()
    if old is not None and new is not None:
        comparable = old.info.capabilities & new.info.capabilities
        one_sided = old.info.capabilities ^ new.info.capabilities
        not_comparable = tuple(sorted(capability.value for capability in one_sided))
        if not hashes_comparable:
            not_comparable += (_CONTENT_HASH,)
    return _RootPair(
        label=label,
        old=old,
        new=new,
        case_insensitive=case_insensitive,
        comparable=comparable,
        hashes_comparable=hashes_comparable,
        not_comparable=not_comparable,
        self_keys=frozenset(self_key(path, case_insensitive=case_insensitive) for path in self_paths),
    )


def _pair_roots(
    old: SnapshotReader, new: SnapshotReader, *, self_paths: tuple[str, ...], hashes_comparable: bool
) -> tuple[_RootPair, ...]:
    """Every label of either snapshot in ascending order, each paired with its two sides."""
    old_roots = {root.info.label: root for root in old.roots()}
    new_roots = {root.info.label: root for root in new.roots()}
    return tuple(
        _pair_root(
            label,
            old_roots.get(label),
            new_roots.get(label),
            self_paths=self_paths,
            hashes_comparable=hashes_comparable,
        )
        for label in sorted(old_roots.keys() | new_roots.keys())
    )


def _unpaired_notice(pair: _RootPair) -> Notice:
    side, category = ("old", DiffCategory.DELETED) if pair.new is None else ("new", DiffCategory.ADDED)
    message = f"root {pair.label} exists only in the {side} snapshot; all its entries are reported as {category.value}"
    return Notice(code=NoticeCode.UNPAIRED_ROOT, message=message)


def _entry_errors_notices(pairs: tuple[_RootPair, ...]) -> tuple[Notice, ...]:
    """One ``ENTRY_ERRORS`` notice per snapshot holding entries it could not read, the old one first.

    ``snap`` warns of those entries when it runs; repeating it here tells the reader of the diff
    that some rows come from a read error rather than a change on disk.
    """
    sides = (
        ("old", DiffCategory.ADDED, sum(pair.old.errors for pair in pairs if pair.old is not None)),
        ("new", DiffCategory.DELETED, sum(pair.new.errors for pair in pairs if pair.new is not None)),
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


def _merged(
    old_rows: Iterator[_Entry], new_rows: Iterator[_Entry]
) -> Iterator[tuple[str, FileRecord | None, FileRecord | None]]:
    """Pair two key-ordered streams: ``(key, old record or None, new record or None)`` in key order."""
    old_item = next(old_rows, None)
    new_item = next(new_rows, None)
    while old_item is not None and new_item is not None:
        old_key, old_record = old_item
        new_key, new_record = new_item
        if old_key < new_key:
            yield old_key, old_record, None
            old_item = next(old_rows, None)
        elif new_key < old_key:
            yield new_key, None, new_record
            new_item = next(new_rows, None)
        else:
            yield old_key, old_record, new_record
            old_item = next(old_rows, None)
            new_item = next(new_rows, None)
    if old_item is not None:
        yield old_item[0], old_item[1], None
        yield from ((key, record, None) for key, record in old_rows)
    if new_item is not None:
        yield new_item[0], None, new_item[1]
        yield from ((key, None, record) for key, record in new_rows)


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


def _side_values(record: FileRecord | None) -> tuple[object, object, object, object]:
    """``(kind, size, mtime_ns, content_hash)`` of one side; all None for a missing side.

    The mtime is None when it lies outside the signed 64-bit range of its column: the column only
    shows the value, the classification compared the exact one (``changed`` names it), and the
    snapshots keep it.
    """
    if record is None:
        return None, None, None, None
    mtime_ns = record.mtime_ns if record.mtime_ns is None or fits_signed_64(record.mtime_ns) else None
    return record.kind.value, record.size, mtime_ns, record.content_hash


def _category(
    pair: _RootPair, classification: Classification, *, path: str, old: FileRecord | None, new: FileRecord | None
) -> DiffCategory:
    """The stored category: ``self`` when the tool's own writes explain the row.

    The row's path and the own paths are compared by :func:`self_key`, so an own file a
    filesystem lists in another Unicode form still matches; the pairing of entries stays exact.
    """
    abs_key = self_key(path, case_insensitive=pair.case_insensitive)
    is_self = explains_as_self(
        abs_key=abs_key,
        old=old,
        new=new,
        classification=classification,
        self_keys=pair.self_keys,
    )
    return DiffCategory.SELF if is_self else classification.category


def _change(pair: _RootPair, key: str, old: FileRecord | None, new: FileRecord | None) -> _Change | None:
    """The output row of one entry pair, or None when nothing comparable differs."""
    classification = classify_pair(old, new, comparable=pair.comparable, hashes_comparable=pair.hashes_comparable)
    if classification is None:
        return None
    record, root = _present(pair, old, new)
    path = display_path(root.os_path, record.rel_path)
    volatile = is_volatile(record.rel_path, root_is_fs_root=is_filesystem_root(root.os_path))
    category = _category(pair, classification, path=path, old=old, new=new)
    old_kind, old_size, old_mtime, old_hash = _side_values(old)
    new_kind, new_size, new_mtime, new_hash = _side_values(new)
    values = (
        pair.label,
        key,
        record.rel_path,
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
    )
    return _Change(values=tuple(bindable(value) for value in values), key=(category, classification.noise, volatile))


def _root_changes(pair: _RootPair, old: SnapshotReader, new: SnapshotReader) -> Iterator[_Change]:
    """The rows of one root label in ascending ``match_key`` order."""
    old_rows = _side_rows(old, pair.old)
    new_rows = _side_rows(new, pair.new)
    try:
        for key, old_record, new_record in _merged(old_rows, new_rows):
            change = _change(pair, key, old_record, new_record)
            if change is not None:
                yield change
    finally:
        # When one side fails mid-stream the other is still suspended on its cursor; close it
        # now, while its connection is open, instead of when the garbage collector finds it.
        old_rows.close()
        new_rows.close()


class _Batch:
    """Collects output rows and inserts them every ``size`` rows, counting them into the tally."""

    def __init__(self, connection: sqlite3.Connection, size: int) -> None:
        self._connection = connection
        self._size = size
        self._rows: list[tuple[object, ...]] = []
        self.tally: dict[_TallyKey, int] = {}

    def add(self, change: _Change) -> None:
        self._rows.append(change.values)
        self.tally[change.key] = self.tally.get(change.key, 0) + 1
        if len(self._rows) >= self._size:
            self.flush()

    def flush(self) -> None:
        if self._rows:
            self._connection.executemany(_INSERT_CHANGE, self._rows)
            self._rows.clear()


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
        for change in _root_changes(pair, inputs.old, inputs.new):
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
        ``ENTRY_ERRORS`` notice per snapshot that recorded entries it could not read, old before new.

    Raises:
        StoreFormatError: An input is not a snapshot store (a diff file included) or holds an
            invalid row.
        SchemaVersionError: An input's schema version is not supported.
        RootMismatchError: A label is held case-insensitive in one snapshot and case-sensitive
            in the other.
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
        ),
    )


__all__ = ["DIFF_APPLICATION_ID", "DIFF_SCHEMA_VERSION", "diff_snapshots"]
