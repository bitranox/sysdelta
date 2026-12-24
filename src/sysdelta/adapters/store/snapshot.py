r"""The ``.sdsnap`` snapshot store: one SQLite file holding the roots, the entries and the metadata.

A snapshot is written to a partial file of its own (``<output>.<random hex>.partial``, see
:func:`~sysdelta.adapters.store.connection.create_partial`) and renamed onto ``<output>`` by
:meth:`SnapshotWriter.finish`, so a finished snapshot is always one complete file, a failed run
never leaves a half-written one under the output name, and two runs writing one output never
write into each other's file.

Stored keys. An entry is identified by its root, its ``match_key`` (the relative path, case-folded
on a case-insensitive root), its exact ``rel_path`` and its ``name_key``: the raw name of an entry
whose name is not valid text, empty for every other one (a :class:`FileRecord` has None there).
Several names can fold to one ``match_key``; the store keeps each as it is and decides nothing about
them, because which entry of one snapshot is which entry of another shows only when both are read
(:mod:`~sysdelta.domain.pairing`). Every read is ordered by all three columns, which is the order
that pairing needs; SQLite compares text by its UTF-8 bytes, which orders it as Python does.

Own entries. ``own_entries`` holds the exact names (``rel_path``, ``name_key``) under which a root
holds the run's own output (``role`` ``file``) and the folder it lies in (``role`` ``folder``). A run
records them because only it knows them; the names are a handful per root.

One name listed twice. A directory that changes while it is read can list one name twice. The
store keeps one row: a row without an error rather than one with, else the one that came later. So
the entries and errors of a root are counted in the table, not while the records arrive.

Times beyond 64 bits. A time column is a signed 64-bit integer. A time outside that range (a
file dated after 2262 or before 1678) is stored as the nearest bound of the range, and its exact
nanosecond count is kept in ``exact_times``, a JSON object of decimal strings keyed by the
column name (``{"mtime_ns": "10413792000000000000"}``); a row whose times all fit has NULL there.
A reader gives the record the exact value back, so two such times still compare.

Every entry row belongs to a ``roots`` row. A reader refuses a snapshot whose entry row names a
``root_id`` with no such row (``StoreFormatError``), rather than leaving that entry out of every
listing, export and diff without a word.

Example:
    >>> hex(SNAPSHOT_APPLICATION_ID)
    '0x53445331'
"""

from __future__ import annotations

import itertools
import json
import re
import sqlite3
from typing import TYPE_CHECKING, Final, Self, TypeVar, cast

from ...application.models import RootCounts, StoredRoot
from ...domain.enums import Capability, EntryKind, ExeType, HashAlgorithm, HashState, OwnRole, SourceKind
from ...domain.errors import StoreAccessError, StoreFormatError, SysdeltaError
from ...domain.paths import match_key, safe_text
from ...domain.records import (
    TIME_NS_MAX,
    TIME_NS_MIN,
    FileRecord,
    OwnEntry,
    RootInfo,
    SnapshotMeta,
    SnapshotOptions,
    fits_signed_64,
)
from .connection import (
    PARTIAL_SUFFIX,
    PreparedOutput,
    bindable,
    create_partial,
    create_store,
    discard_partial,
    fetched_rows,
    open_reader,
    other_partials,
    prepare_output,
    put_in_place,
    read_identity,
    schema_error,
    store_error,
)
from .registry_tables import REGISTRY_SCHEMA, RegistryTableWriter, registry_rows

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from pathlib import Path
    from types import TracebackType

    from ...domain.registry import RegistryItem
    from ...domain.registry_changes import RegistryRow

#: ``PRAGMA application_id`` of a snapshot store: ASCII ``SDS1``.
SNAPSHOT_APPLICATION_ID: Final = 1396986673
#: ``PRAGMA user_version`` of the schema this release writes, the only one it reads.
SNAPSHOT_SCHEMA_VERSION: Final = 4

_FORMAT_NAME: Final = "sdsnap"


_SCHEMA: Final = (
    """
PRAGMA application_id = 1396986673;
PRAGMA user_version = 4;

CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;

CREATE TABLE roots (
    root_id INTEGER PRIMARY KEY,
    label TEXT NOT NULL UNIQUE,
    source_kind TEXT NOT NULL,
    os_path TEXT NOT NULL,
    fs_type TEXT,
    case_insensitive INTEGER NOT NULL,
    capabilities TEXT NOT NULL,
    entries INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE files (
    root_id INTEGER NOT NULL REFERENCES roots(root_id),
    match_key TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    kind TEXT NOT NULL,
    size INTEGER,
    mode INTEGER,
    uid INTEGER,
    gid INTEGER,
    owner TEXT,
    grp TEXT,
    win_attributes INTEGER,
    reparse_tag INTEGER,
    link_target TEXT,
    file_id TEXT,
    name_key TEXT NOT NULL,
    nlink INTEGER,
    mtime_ns INTEGER,
    ctime_ns INTEGER,
    atime_ns INTEGER,
    birth_ns INTEGER,
    acl_hash TEXT,
    acl_text TEXT,
    exe_type TEXT,
    signature TEXT,
    hash_state TEXT NOT NULL,
    content_hash TEXT,
    text_content TEXT,
    error TEXT,
    exact_times TEXT,
    PRIMARY KEY (root_id, match_key, rel_path, name_key)
) WITHOUT ROWID;

CREATE TABLE own_entries (
    root_id INTEGER NOT NULL REFERENCES roots(root_id),
    rel_path TEXT NOT NULL,
    name_key TEXT NOT NULL,
    role TEXT NOT NULL,
    PRIMARY KEY (root_id, rel_path, name_key, role)
) WITHOUT ROWID;
"""
    + REGISTRY_SCHEMA
)

_INSERT_ROOT: Final = (
    "INSERT INTO roots (label, source_kind, os_path, fs_type, case_insensitive, capabilities) VALUES (?, ?, ?, ?, ?, ?)"
)
_INSERT_OWN_ENTRY: Final = "INSERT OR IGNORE INTO own_entries (root_id, rel_path, name_key, role) VALUES (?, ?, ?, ?)"
_SELECT_OWN_ENTRIES: Final = (
    "SELECT rel_path, name_key, role FROM own_entries WHERE root_id = ? ORDER BY rel_path, name_key, role"
)
_SELECT_CASE: Final = "SELECT case_insensitive FROM roots WHERE root_id = ?"
#: A name listed twice keeps one row: one without an error rather than one with, else the later one.
_INSERT_FILE: Final = (
    "INSERT INTO files (root_id, match_key, rel_path, kind, size, mode, uid, gid, owner, grp, "
    "win_attributes, reparse_tag, link_target, file_id, name_key, nlink, mtime_ns, ctime_ns, atime_ns, "
    "birth_ns, acl_hash, acl_text, exe_type, signature, hash_state, content_hash, text_content, error, "
    "exact_times) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
    "ON CONFLICT (root_id, match_key, rel_path, name_key) DO UPDATE SET "
    "kind = excluded.kind, size = excluded.size, mode = excluded.mode, uid = excluded.uid, "
    "gid = excluded.gid, owner = excluded.owner, grp = excluded.grp, "
    "win_attributes = excluded.win_attributes, reparse_tag = excluded.reparse_tag, "
    "link_target = excluded.link_target, file_id = excluded.file_id, nlink = excluded.nlink, "
    "mtime_ns = excluded.mtime_ns, ctime_ns = excluded.ctime_ns, atime_ns = excluded.atime_ns, "
    "birth_ns = excluded.birth_ns, acl_hash = excluded.acl_hash, acl_text = excluded.acl_text, "
    "exe_type = excluded.exe_type, signature = excluded.signature, hash_state = excluded.hash_state, "
    "content_hash = excluded.content_hash, text_content = excluded.text_content, error = excluded.error, "
    "exact_times = excluded.exact_times "
    "WHERE files.error IS NOT NULL OR excluded.error IS NULL"
)
_INSERT_META: Final = "INSERT INTO meta (key, value) VALUES (?, ?)"
_UPDATE_COUNTERS: Final = (
    "UPDATE roots SET "
    "entries = (SELECT COUNT(*) FROM files WHERE files.root_id = roots.root_id) "
    "+ (SELECT COUNT(*) FROM registry_keys AS k WHERE k.root_id = roots.root_id) "
    "+ (SELECT COUNT(*) FROM registry_keys AS k JOIN registry_values AS v ON v.key_id = k.key_id "
    "WHERE k.root_id = roots.root_id), "
    "errors = (SELECT COUNT(*) FROM files WHERE files.root_id = roots.root_id AND files.error IS NOT NULL) "
    "+ (SELECT COUNT(*) FROM registry_keys AS k WHERE k.root_id = roots.root_id AND k.error IS NOT NULL) "
    "RETURNING root_id, entries, errors"
)
_SELECT_META: Final = "SELECT key, value FROM meta"
_SELECT_ROOTS: Final = (
    "SELECT root_id, label, source_kind, os_path, fs_type, case_insensitive, capabilities, entries, errors "
    "FROM roots ORDER BY root_id"
)
#: A LEFT JOIN, so an entry whose root has no ``roots`` row still arrives (its label NULL) and is
#: refused, rather than dropped by an inner join.
_SELECT_FILES: Final = (
    "SELECT roots.label AS stored_label, files.root_id, files.match_key, files.rel_path, files.kind, "
    "files.size, files.mode, files.uid, files.gid, files.owner, files.grp, files.win_attributes, "
    "files.reparse_tag, files.link_target, files.file_id, files.name_key, files.nlink, files.mtime_ns, "
    "files.ctime_ns, files.atime_ns, files.birth_ns, files.acl_hash, files.acl_text, files.exe_type, "
    "files.signature, files.hash_state, files.content_hash, files.error, files.exact_times "
    "FROM files LEFT JOIN roots ON roots.root_id = files.root_id "
    "ORDER BY roots.label, files.match_key, files.rel_path, files.name_key"
)
_SELECT_FILES_OF_LABEL: Final = (
    "SELECT roots.label AS stored_label, files.match_key, files.rel_path, files.kind, files.size, files.mode, "
    "files.uid, files.gid, files.owner, files.grp, files.win_attributes, files.reparse_tag, files.link_target, "
    "files.file_id, files.name_key, files.nlink, files.mtime_ns, files.ctime_ns, files.atime_ns, "
    "files.birth_ns, files.acl_hash, files.acl_text, files.exe_type, files.signature, files.hash_state, "
    "files.content_hash, files.error, files.exact_times "
    "FROM files JOIN roots ON roots.root_id = files.root_id WHERE roots.label = ? "
    "ORDER BY roots.label, files.match_key, files.rel_path, files.name_key"
)
_SELECT_ROOT_FILES: Final = (
    "SELECT match_key, rel_path, kind, size, mode, uid, gid, owner, grp, win_attributes, reparse_tag, "
    "link_target, file_id, name_key, nlink, mtime_ns, ctime_ns, atime_ns, birth_ns, acl_hash, acl_text, "
    "exe_type, signature, hash_state, content_hash, error, exact_times "
    "FROM files WHERE root_id = ? ORDER BY match_key, rel_path, name_key"
)
#: The time columns, in ``files`` order; ``exact_times`` keys are these names.
_TIME_COLUMNS: Final = ("mtime_ns", "ctime_ns", "atime_ns", "birth_ns")
#: An exact time in ``exact_times``: a decimal integer, at most 40 digits (the walker's values
#: come from ``os.stat`` and stay far below that).
_EXACT_TIME_TEXT: Final = re.compile(r"-?[0-9]{1,40}")
#: The longest ``exact_times`` text read: four keys with 40-digit values fit in about 220
#: characters, and the bound keeps a crafted store's nesting far below the JSON parser's
#: recursion limit.
_EXACT_TIMES_MAX_LENGTH: Final = 512
#: An entry whose ``root_id`` lies below, between or above the ``root_id`` values of ``roots``.
#: Each is one seek on the ``files`` primary key, where ``NOT IN (SELECT root_id FROM roots)``
#: would read every entry row. A NULL ``root_id`` cannot be stored: it is part of the primary key
#: of a ``WITHOUT ROWID`` table.
#: The registry keys are looked up the same way, through their index.
_SELECT_ROOT_ID_BELOW: Final = (
    "SELECT * FROM (SELECT root_id FROM files WHERE root_id < ?1 LIMIT 1) "
    "UNION ALL SELECT * FROM (SELECT root_id FROM registry_keys WHERE root_id < ?1 LIMIT 1)"
)
_SELECT_ROOT_ID_BETWEEN: Final = (
    "SELECT * FROM (SELECT root_id FROM files WHERE root_id > ?1 AND root_id < ?2 LIMIT 1) "
    "UNION ALL SELECT * FROM (SELECT root_id FROM registry_keys WHERE root_id > ?1 AND root_id < ?2 LIMIT 1)"
)
_SELECT_ROOT_ID_ABOVE: Final = (
    "SELECT * FROM (SELECT root_id FROM files WHERE root_id > ?1 LIMIT 1) "
    "UNION ALL SELECT * FROM (SELECT root_id FROM registry_keys WHERE root_id > ?1 LIMIT 1)"
)
_SELECT_ANY_ROOT_ID: Final = (
    "SELECT * FROM (SELECT root_id FROM files LIMIT 1) "
    "UNION ALL SELECT * FROM (SELECT root_id FROM registry_keys LIMIT 1)"
)


def _file_values(record: FileRecord) -> tuple[object, ...]:
    """The bound values of *record* for the ``files`` columns after ``root_id`` and ``match_key``."""
    values = (
        record.rel_path,
        record.kind.value,
        record.size,
        record.mode,
        record.uid,
        record.gid,
        record.owner,
        record.group,
        record.win_attributes,
        record.reparse_tag,
        record.link_target,
        record.file_id,
        record.name_key or "",
        record.nlink,
        *(_column_time(value) for value in _times_of(record)),
        record.acl_hash,
        record.acl_text,
        None if record.exe_type is None else record.exe_type.value,
        record.signature,
        record.hash_state.value,
        record.content_hash,
        record.text_content,
        record.error,
        _exact_times_text(record),
    )
    return tuple(bindable(value) for value in values)


def _times_of(record: FileRecord) -> tuple[int | None, int | None, int | None, int | None]:
    """The times of *record* in ``_TIME_COLUMNS`` order."""
    return (record.mtime_ns, record.ctime_ns, record.atime_ns, record.birth_ns)


def _column_time(value: int | None) -> int | None:
    """*value* as its 64-bit column holds it: unchanged when it fits, else the nearest bound."""
    if value is None or fits_signed_64(value):
        return value
    return TIME_NS_MAX if value > TIME_NS_MAX else TIME_NS_MIN


def _exact_times_text(record: FileRecord) -> str | None:
    """The ``exact_times`` value of *record*: its times beyond 64 bits as decimal text, or None."""
    exact = {
        name: str(value)
        for name, value in zip(_TIME_COLUMNS, _times_of(record), strict=True)
        if value is not None and not fits_signed_64(value)
    }
    return _json_text(exact) if exact else None


def _json_text(value: object) -> str:
    """JSON as stored in a column: sorted keys, ASCII only."""
    return json.dumps(value, sort_keys=True, ensure_ascii=True)


def _options_json(options: SnapshotOptions) -> str:
    return _json_text(
        {
            "max_hash_size": options.max_hash_size,
            "keep_text_under": options.keep_text_under,
            "one_file_system": options.one_file_system,
            "signatures": options.signatures,
            "excludes": [safe_text(pattern) for pattern in options.excludes],
            "system": options.system,
        }
    )


def _meta_rows(meta: SnapshotMeta) -> tuple[tuple[str, object], ...]:
    """The ``meta`` rows of a finished snapshot, every value text."""
    return (
        ("format", _FORMAT_NAME),
        ("schema_version", str(SNAPSHOT_SCHEMA_VERSION)),
        ("tool_version", bindable(meta.tool_version)),
        ("host", bindable(meta.host)),
        ("os", bindable(meta.os)),
        ("os_release", bindable(meta.os_release)),
        ("started_utc", bindable(meta.started_utc)),
        ("finished_utc", bindable(meta.finished_utc)),
        ("hash_algorithm", meta.hash_algorithm.value),
        ("atime_policy", bindable(meta.atime_policy)),
        ("options", _options_json(meta.options)),
        ("self_paths", _json_text([safe_text(path) for path in meta.self_paths])),
        ("self_programs", _json_text([safe_text(path) for path in meta.self_programs])),
    )


class SnapshotWriter:
    """Writes one snapshot to its own partial file and renames it onto ``<output>`` when finished.

    Satisfies :class:`~sysdelta.application.ports.SnapshotSink`. Built by :func:`create_snapshot`.
    """

    def __init__(self, connection: sqlite3.Connection, *, output: PreparedOutput, partial: Path) -> None:
        """Take over an open *connection* to *partial* whose schema already exists."""
        self._connection: sqlite3.Connection | None = connection
        self._output = output
        self._partial = partial
        self._registry = RegistryTableWriter()
        self._handed_over = False

    @property
    def partial_path(self) -> Path:
        """The file this writer writes; it becomes the output at :meth:`finish`."""
        return self._partial

    def leftover_partials(self) -> Iterator[Path]:
        """Yield the other partial files of this writer's output, found in its directory now.

        Each one is another run's: one that stopped before it finished, or one that is writing
        the same output at this moment. None is removed (see
        :func:`~sysdelta.adapters.store.connection.other_partials`).

        Yields:
            The path of each partial file of the output other than :attr:`partial_path`.

        Raises:
            OSError: The output's directory cannot be listed to the end.
        """
        return other_partials(self._output.path, own=self._partial)

    def _open(self) -> sqlite3.Connection:
        if self._connection is None:
            raise StoreAccessError(f"{self._partial}: the snapshot writer is already closed")
        return self._connection

    def add_root(self, info: RootInfo) -> int:
        """Store *info* and return its ``root_id`` (1, 2, ... in call order).

        Raises:
            StoreAccessError: The root cannot be written (for example a duplicate label).
        """
        connection = self._open()
        capabilities = _json_text(sorted(capability.value for capability in info.capabilities))
        values = (info.label, info.source_kind.value, info.os_path, info.fs_type, int(info.case_insensitive))
        try:
            cursor = connection.execute(_INSERT_ROOT, (*(bindable(value) for value in values), capabilities))
            connection.commit()
        except sqlite3.Error as exc:
            raise store_error(exc, self._partial) from exc
        root_id = cursor.lastrowid
        if root_id is None:  # pragma: no cover - an INSERT into a rowid table always sets it
            raise StoreAccessError(f"{self._partial}: the root was not stored")
        return root_id

    def add_files(self, root_id: int, records: Sequence[FileRecord]) -> None:
        """Store *records* of root *root_id* in one transaction.

        A record whose name the root already holds replaces the stored one, unless it has an
        error and the stored one has none.

        Raises:
            StoreAccessError: A record cannot be written, or *root_id* was never added.
        """
        connection = self._open()
        try:
            case_insensitive = self._case_insensitive(connection, root_id)
            for record in records:
                key = match_key(safe_text(record.rel_path), case_insensitive=case_insensitive)
                connection.execute(_INSERT_FILE, (root_id, bindable(key), *_file_values(record)))
            connection.commit()
        except sqlite3.Error as exc:
            raise store_error(exc, self._partial) from exc
        except OverflowError as exc:
            # Binding an integer beyond 64 bits raises this, not a sqlite3.Error. Times beyond
            # 64 bits are stored as a bound plus their exact text, so only another integer
            # field (a size, a mode) from another producer of records can get here.
            raise StoreAccessError(f"{self._partial}: cannot access the store: {exc}") from exc

    def add_registry_items(self, root_id: int, items: Sequence[RegistryItem]) -> None:
        """Store *items* of registry root *root_id* in one transaction, in the order the walk yielded them.

        A root's items may come in several calls, but not mixed with another root's.

        Raises:
            StoreAccessError: An item cannot be written.
        """
        connection = self._open()
        try:
            self._registry.add(connection, root_id, items)
            connection.commit()
        except sqlite3.Error as exc:
            raise store_error(exc, self._partial) from exc

    def add_own_entries(self, root_id: int, entries: Sequence[OwnEntry]) -> None:
        """Store which names of root *root_id* are sysdelta's own; a name stored before stays once.

        Raises:
            StoreAccessError: An entry cannot be written.
        """
        connection = self._open()
        try:
            for entry in entries:
                name = (bindable(safe_text(entry.rel_path)), entry.name_key or "")
                connection.execute(_INSERT_OWN_ENTRY, (root_id, *name, entry.role.value))
            connection.commit()
        except sqlite3.Error as exc:
            raise store_error(exc, self._partial) from exc

    def _case_insensitive(self, connection: sqlite3.Connection, root_id: int) -> bool:
        row = connection.execute(_SELECT_CASE, (root_id,)).fetchone()
        if row is None:
            raise StoreAccessError(f"{self._partial}: root {root_id} was never added")
        return bool(row[0])

    def finish(self, meta: SnapshotMeta) -> dict[int, RootCounts]:
        """Write *meta* and the root counters, close the file and rename it onto the output.

        Without ``force`` a file that appeared at the output after :func:`create_snapshot`
        checked it is not replaced (see :func:`~sysdelta.adapters.store.connection.put_in_place`).
        Once the rename is attempted the partial file is no longer this writer's to delete: a
        refused or failed rename keeps the finished snapshot there and names it in the error,
        and :meth:`abort` then leaves it. A failure before that (writing the meta) leaves the
        partial file to :meth:`abort`, which deletes it.

        Returns:
            The stored entries and errors of every root, by ``root_id``.

        Raises:
            OutputExistsError: ``force`` is not set and a file appeared at the output; the
                message names the kept partial file.
            StoreAccessError: The file cannot be written, or cannot be renamed (then the message
                names the kept partial file).
        """
        connection = self._open()
        try:
            connection.executemany(_INSERT_META, _meta_rows(meta))
            counts = {
                root_id: RootCounts(entries=entries, errors=errors)
                for root_id, entries, errors in connection.execute(_UPDATE_COUNTERS)
            }
            connection.commit()
        except sqlite3.Error as exc:
            raise store_error(exc, self._partial) from exc
        connection.close()
        self._connection = None
        self._handed_over = True
        put_in_place(self._partial, self._output, what="snapshot")
        return counts

    def abort(self) -> None:
        """Close the file and delete this writer's partial file; safe to call twice and after ``finish``.

        After ``finish`` attempted the rename the partial file is not deleted: it was placed,
        kept with the finished snapshot and named in the error, or already removed by the
        placement.
        """
        if self._connection is not None:
            self._connection.close()
            self._connection = None
        if self._handed_over:
            return
        discard_partial(self._partial)


def create_snapshot(output: Path, *, force: bool) -> SnapshotWriter:
    """Start a snapshot store that :meth:`SnapshotWriter.finish` puts at the absolute *output*.

    Checks, in this order: *output* is a directory or another non-regular file (refused with or
    without *force*); *output* exists (a dangling symbolic link included) and *force* is not set.
    Then it creates a partial file of
    its own beside *output* (exclusively, mode 0600 on POSIX, before SQLite opens it) and the
    database with the schema in it. A partial file another run left or still writes is not
    touched. *output* itself is not touched until ``finish``.

    Args:
        output: Absolute path of the snapshot file.
        force: Whether an existing snapshot file may be replaced.

    Returns:
        The writer of the new snapshot.

    Raises:
        StoreAccessError: *output* is not usable, or the file cannot be created (the
            ``OSError`` or ``sqlite3.Error`` is the ``__cause__``).
        OutputExistsError: *output* exists and *force* is not set.
    """
    target = prepare_output(output, force=force)
    partial = create_partial(output)
    try:
        connection = create_store(partial, _SCHEMA)
    except BaseException:
        discard_partial(partial)
        raise
    return SnapshotWriter(connection, output=target, partial=partial)


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError(f"expected text, found {type(value).__name__}")
    return value


def _name_key(value: object) -> str | None:
    """The hex of a raw name, None for the empty text of every other entry; ``ValueError`` for no hex."""
    text = _text(value)
    bytes.fromhex(text)
    return text or None


def _optional_text(value: object) -> str | None:
    return None if value is None else _text(value)


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"expected an integer, found {type(value).__name__}")
    return value


def _optional_exe_type(value: object) -> ExeType | None:
    return None if value is None else ExeType(_text(value))


def _record_from_row(row: sqlite3.Row) -> FileRecord:
    """Decode one ``files`` row; ``ValueError`` when a column holds a value it cannot hold.

    ``text_content`` is left None: no reader (diff, show, export) uses kept text, and loading it
    would read every stored text, up to 16 MiB per entry, for nothing.
    """
    exact = _exact_times(row["exact_times"])
    mtime_ns, ctime_ns, atime_ns, birth_ns = (_stored_time(row, name, exact) for name in _TIME_COLUMNS)
    return FileRecord(
        rel_path=_text(row["rel_path"]),
        kind=EntryKind(_text(row["kind"])),
        size=_optional_int(row["size"]),
        mode=_optional_int(row["mode"]),
        uid=_optional_int(row["uid"]),
        gid=_optional_int(row["gid"]),
        owner=_optional_text(row["owner"]),
        group=_optional_text(row["grp"]),
        win_attributes=_optional_int(row["win_attributes"]),
        reparse_tag=_optional_int(row["reparse_tag"]),
        link_target=_optional_text(row["link_target"]),
        file_id=_optional_text(row["file_id"]),
        name_key=_name_key(row["name_key"]),
        nlink=_optional_int(row["nlink"]),
        mtime_ns=mtime_ns,
        ctime_ns=ctime_ns,
        atime_ns=atime_ns,
        birth_ns=birth_ns,
        acl_hash=_optional_text(row["acl_hash"]),
        acl_text=_optional_text(row["acl_text"]),
        exe_type=_optional_exe_type(row["exe_type"]),
        signature=_optional_text(row["signature"]),
        hash_state=HashState(_text(row["hash_state"])),
        content_hash=_optional_text(row["content_hash"]),
        error=_optional_text(row["error"]),
    )


def _own_entry_from_row(row: sqlite3.Row) -> OwnEntry:
    """The :class:`OwnEntry` of one ``own_entries`` row; ``ValueError`` for a value it cannot hold."""
    return OwnEntry(
        rel_path=_text(row["rel_path"]), name_key=_name_key(row["name_key"]), role=OwnRole(_text(row["role"]))
    )


def _exact_times(value: object) -> dict[str, int]:
    """Decode ``exact_times``: each named time beyond 64 bits; empty for NULL."""
    if value is None:
        return {}
    text = _text(value)
    if len(text) > _EXACT_TIMES_MAX_LENGTH:
        raise ValueError(f"exact_times is longer than {_EXACT_TIMES_MAX_LENGTH} characters")
    parsed = _json_value(text)
    if not isinstance(parsed, dict) or not parsed:
        raise ValueError("exact_times is not a non-empty JSON object")
    # json.loads builds an object's keys as str and its values as JSON values.
    entries = cast("dict[str, object]", parsed)
    exact: dict[str, int] = {}
    for name, text in entries.items():
        if name not in _TIME_COLUMNS:
            raise ValueError(f"exact_times names {name!r}, which is not a time column")
        if not isinstance(text, str) or _EXACT_TIME_TEXT.fullmatch(text) is None:
            raise ValueError(f"exact_times holds no decimal integer text for {name}")
        number = int(text)
        if fits_signed_64(number):
            raise ValueError(f"exact_times holds a {name} that fits its column")
        exact[name] = number
    return exact


def _stored_time(row: sqlite3.Row, name: str, exact: dict[str, int]) -> int | None:
    """The time *name* of a row: its column, or the exact value beside it for a time beyond 64 bits."""
    column = _optional_int(row[name])
    if name not in exact:
        return column
    value = exact[name]
    if column != _column_time(value):
        raise ValueError(f"{name} does not hold the bound of its exact value")
    return value


def _json_value(text: str) -> object:
    value: object = json.loads(text)
    return value


def _options_from_json(text: str) -> SnapshotOptions:
    """Decode the ``options`` meta entry; a ``ValueError`` names the entry or the option it refuses."""
    try:
        value = _json_value(text)
    except ValueError as exc:
        raise ValueError(f"options: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError("options is not a JSON object")
    # json.loads builds an object's keys as str and its values as JSON values.
    options = cast("dict[str, object]", value)
    return SnapshotOptions(
        max_hash_size=_option(options, "max_hash_size", _optional_int),
        keep_text_under=_option(options, "keep_text_under", _optional_int),
        one_file_system=_option(options, "one_file_system", _flag),
        signatures=_option(options, "signatures", _flag),
        excludes=_option(options, "excludes", _text_list),
        system=_option(options, "system", _flag),
    )


_DecodedOption = TypeVar("_DecodedOption")


def _option(options: dict[str, object], name: str, decode: Callable[[object], _DecodedOption]) -> _DecodedOption:
    """Decode the option *name*; a refusal is prefixed ``options.<name>:`` so it says which one."""
    try:
        return decode(options.get(name))
    except ValueError as exc:
        raise ValueError(f"options.{name}: {exc}") from exc


def _flag(value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError("expected true or false")
    return value


def _text_list(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError("expected a JSON array")
    # json.loads builds an array as a list of JSON values.
    return tuple(_text(item) for item in cast("list[object]", value))


def _meta_from_rows(rows: dict[str, str]) -> SnapshotMeta:
    """Decode the ``meta`` rows; ``KeyError`` or ``ValueError`` when one is missing or invalid."""
    if rows["format"] != _FORMAT_NAME:
        raise ValueError(f"format is {rows['format']!r}")
    return SnapshotMeta(
        tool_version=rows["tool_version"],
        host=rows["host"],
        os=rows["os"],
        os_release=rows["os_release"],
        started_utc=rows["started_utc"],
        finished_utc=rows["finished_utc"],
        hash_algorithm=HashAlgorithm(rows["hash_algorithm"]),
        options=_options_from_json(rows["options"]),
        self_paths=_text_list(_json_value(rows["self_paths"])),
        self_programs=_text_list(_json_value(rows["self_programs"])),
        atime_policy=rows["atime_policy"],
    )


def _root_from_row(row: sqlite3.Row) -> StoredRoot:
    capabilities = _text_list(_json_value(_text(row["capabilities"])))
    info = RootInfo(
        label=_text(row["label"]),
        source_kind=SourceKind(_text(row["source_kind"])),
        os_path=_text(row["os_path"]),
        fs_type=_optional_text(row["fs_type"]),
        case_insensitive=bool(_optional_int(row["case_insensitive"])),
        capabilities=frozenset(Capability(value) for value in capabilities),
    )
    entries = _optional_int(row["entries"]) or 0
    errors = _optional_int(row["errors"]) or 0
    return StoredRoot(root_id=_optional_int(row["root_id"]) or 0, info=info, entries=entries, errors=errors)


class SnapshotReader:
    """Read access to a finished snapshot; a context manager that closes the file on exit.

    Built by :func:`open_snapshot`. ``meta`` is read when the file is opened; entries are
    streamed from a cursor and never collected into a list.
    """

    def __init__(self, connection: sqlite3.Connection, *, path: Path, meta: SnapshotMeta) -> None:
        """Take over an open, already validated read-only *connection* to *path*."""
        self._connection = connection
        self._path = path
        self.meta = meta

    def __enter__(self) -> Self:
        """Return the reader itself."""
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        """Close the file."""
        self.close()

    def close(self) -> None:
        """Close the file; safe to call twice."""
        self._connection.close()

    def roots(self) -> tuple[StoredRoot, ...]:
        """Every root of the snapshot, ordered by ``root_id``.

        The entries are checked against these roots here: every reader of the entries asks for
        the roots first, and a diff reads each root's entries by its ``root_id``, so an entry of a
        root with no row would be skipped by all of them.

        Raises:
            StoreFormatError: A root row holds a value it cannot hold, or an entry row names a
                ``root_id`` that has no root row.
            StoreAccessError: The file cannot be read.
        """
        rows = tuple(self._rows(_SELECT_ROOTS, ()))
        try:
            roots = tuple(_root_from_row(row) for row in rows)
        except ValueError as exc:
            raise StoreFormatError(f"{self._path}: invalid root row: {exc}") from exc
        self._refuse_entries_outside(sorted(root.root_id for root in roots))
        return roots

    def _refuse_entries_outside(self, root_ids: Sequence[int]) -> None:
        """Refuse an entry row whose ``root_id`` is none of the ascending *root_ids*."""
        for sql, parameters in _root_id_gaps(root_ids):
            found = next(self._rows(sql, parameters), None)
            if found is not None:
                raise _no_roots_row(self._path, found["root_id"])

    def files(self, label: str | None = None) -> Iterator[tuple[str, FileRecord]]:
        """Yield ``(root label, record)`` ordered by root label, then ``match_key``, then exact name.

        Kept text is not read: every record has ``text_content`` None.

        Args:
            label: Only the entries of the root with this label; None for every root.

        Raises:
            StoreFormatError: A row holds a value it cannot hold.
            StoreAccessError: The file cannot be read.
        """
        if label is None:
            rows = self._rows(_SELECT_FILES, ())
        else:
            rows = self._rows(_SELECT_FILES_OF_LABEL, (bindable(label),))
        for row in rows:
            stored_label = row["stored_label"]
            if stored_label is None:
                raise _no_roots_row(self._path, row["root_id"])
            yield _text(stored_label), self._decode(row)

    def root_files(self, root_id: int) -> Iterator[tuple[str, FileRecord]]:
        """Yield ``(stored match_key, record)`` of one root, ascending by key, path and name key.

        This is the order :func:`~sysdelta.domain.pairing.pair_entries` needs.

        Kept text is not read: every record has ``text_content`` None.

        Raises:
            StoreFormatError: A row holds a value it cannot hold.
            StoreAccessError: The file cannot be read.
        """
        for row in self._rows(_SELECT_ROOT_FILES, (root_id,)):
            yield _text(row["match_key"]), self._decode(row)

    def registry_rows(self, root_id: int) -> Iterator[RegistryRow]:
        """Yield the keys and values of one registry root in the order a comparison needs.

        Raises:
            StoreFormatError: A row holds a value it cannot hold.
            StoreAccessError: The file cannot be read.
        """
        try:
            yield from registry_rows(self._rows, root_id)
        except ValueError as exc:
            raise StoreFormatError(f"{self._path}: invalid registry row: {exc}") from exc

    def own_entries(self, root_id: int) -> Iterator[OwnEntry]:
        """Yield the names of one root that the snapshot's run recorded as sysdelta's own.

        Raises:
            StoreFormatError: A row holds a value it cannot hold.
            StoreAccessError: The file cannot be read.
        """
        for row in self._rows(_SELECT_OWN_ENTRIES, (root_id,)):
            yield self._decode_own_entry(row)

    def _decode_own_entry(self, row: sqlite3.Row) -> OwnEntry:
        try:
            return _own_entry_from_row(row)
        except ValueError as exc:
            raise StoreFormatError(f"{self._path}: invalid own entry row: {exc}") from exc

    def _decode(self, row: sqlite3.Row) -> FileRecord:
        try:
            return _record_from_row(row)
        except ValueError as exc:
            raise StoreFormatError(f"{self._path}: invalid entry row: {exc}") from exc

    def _rows(self, sql: str, parameters: tuple[object, ...]) -> Iterator[sqlite3.Row]:
        """The rows *sql* selects, fetched one at a time by :func:`fetched_rows`."""
        try:
            cursor = self._connection.execute(sql, parameters)
        except sqlite3.Error as exc:
            raise store_error(exc, self._path) from exc
        return fetched_rows(cursor, self._path)


def _root_id_gaps(root_ids: Sequence[int]) -> Iterator[tuple[str, tuple[int, ...]]]:
    """The queries that find an entry whose ``root_id`` lies outside the ascending *root_ids*.

    Example:
        >>> [parameters for _, parameters in _root_id_gaps([1, 3])]
        [(1,), (1, 3), (3,)]
        >>> [parameters for _, parameters in _root_id_gaps([])]
        [()]
    """
    if not root_ids:
        yield _SELECT_ANY_ROOT_ID, ()
        return
    yield _SELECT_ROOT_ID_BELOW, (root_ids[0],)
    for low, high in itertools.pairwise(root_ids):
        yield _SELECT_ROOT_ID_BETWEEN, (low, high)
    yield _SELECT_ROOT_ID_ABOVE, (root_ids[-1],)


def _no_roots_row(path: Path, root_id: object) -> StoreFormatError:
    """The refusal of an entry row whose *root_id* has no ``roots`` row."""
    return StoreFormatError(f"{path}: invalid entry row: root_id {root_id!r} has no roots row")


def _read_meta(connection: sqlite3.Connection, path: Path) -> SnapshotMeta:
    try:
        rows = {_text(key): _text(value) for key, value in connection.execute(_SELECT_META)}
    except sqlite3.Error as exc:
        raise store_error(exc, path) from exc
    except ValueError as exc:
        raise StoreFormatError(f"{path}: invalid snapshot metadata: {exc}") from exc
    try:
        return _meta_from_rows(rows)
    except KeyError as exc:
        raise StoreFormatError(f"{path}: the snapshot metadata has no {exc} entry") from exc
    except ValueError as exc:
        raise StoreFormatError(f"{path}: invalid snapshot metadata: {exc}") from exc


def _validate_schema(connection: sqlite3.Connection, path: Path) -> None:
    """Refuse the store at *path* unless it is a snapshot of the schema this release writes."""
    application_id, user_version = read_identity(connection, path)
    if application_id != SNAPSHOT_APPLICATION_ID:
        raise StoreFormatError(f"{path}: not a sysdelta snapshot")
    if user_version != SNAPSHOT_SCHEMA_VERSION:
        raise schema_error(
            path,
            kind="snapshot",
            found=user_version,
            supported=SNAPSHOT_SCHEMA_VERSION,
            redo="take the snapshot again",
        )


def open_snapshot(path: Path) -> SnapshotReader:
    """Open the finished snapshot at the absolute *path* for reading.

    Args:
        path: Absolute path of a ``.sdsnap`` file.

    Returns:
        A reader; use it as a context manager or call ``close()``.

    Raises:
        StoreFormatError: The file is not a SQLite database, not a snapshot store, or its
            metadata is invalid; the message names *path*.
        SchemaVersionError: The store's schema version is not supported.
        StoreAccessError: The file cannot be opened or read.
    """
    connection = open_reader(path)
    connection.row_factory = sqlite3.Row
    try:
        _validate_schema(connection, path)
        meta = _read_meta(connection, path)
    except SysdeltaError:
        connection.close()
        raise
    return SnapshotReader(connection, path=path, meta=meta)


__all__ = [
    "PARTIAL_SUFFIX",
    "SNAPSHOT_APPLICATION_ID",
    "SNAPSHOT_SCHEMA_VERSION",
    "SnapshotReader",
    "SnapshotWriter",
    "create_snapshot",
    "open_snapshot",
]
