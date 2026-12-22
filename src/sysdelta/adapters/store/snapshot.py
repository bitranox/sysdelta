r"""The ``.sdsnap`` snapshot store: one SQLite file holding the roots, the entries and the metadata.

A snapshot is written to a partial file of its own (``<output>.<random hex>.partial``, see
:func:`~sysdelta.adapters.store.connection.create_partial`) and renamed onto ``<output>`` by
:meth:`SnapshotWriter.finish`, so a finished snapshot is always one complete file, a failed run
never leaves a half-written one under the output name, and two runs writing one output never
write into each other's file.

Stored keys. Entries are paired across two snapshots by ``match_key`` (the relative path,
case-folded on a case-insensitive root). Two entries of one root can share that key; the one
smallest by ``(rel_path, file_id or "", name_key or "")`` keeps it and every other one gets a
suffixed key, so the stored keys never depend on the order the entries arrive in:

* single suffix ``match_key + "\x1f" + rel_path`` for the smallest of the losers sharing one
  ``rel_path``, ordered by ``(file_id or "", name_key or "")``;
* double suffix ``match_key + "\x1f" + rel_path + "\x1f" + (file_id or "")``, followed by
  ``"\x1f" + name_key`` when there is one, for every other loser.

The comparisons use the text exactly as it is stored (after ``safe_text``). The writer keeps
nothing per entry: whether a key is taken, and by which entry, is read back from the table by
its primary key when an insert meets an existing key.

Times beyond 64 bits. A time column is a signed 64-bit integer. A time outside that range (a
file dated after 2262 or before 1678) is stored as the nearest bound of the range, and its exact
nanosecond count is kept in ``exact_times``, a JSON object of decimal strings keyed by the
column name (``{"mtime_ns": "10413792000000000000"}``); a row whose times all fit has NULL there.
A reader gives the record the exact value back, so two such times still compare. Schema 2 added
the column; a store of schema 1 holds NULL for such a time and is read as it is.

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
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Self, TypeVar, cast

from ...application.models import StoredRoot
from ...domain.enums import Capability, EntryKind, ExeType, HashAlgorithm, HashState, SourceKind
from ...domain.errors import SchemaVersionError, StoreAccessError, StoreFormatError, SysdeltaError
from ...domain.paths import match_key, safe_text
from ...domain.records import (
    TIME_NS_MAX,
    TIME_NS_MIN,
    FileRecord,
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
    store_error,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from pathlib import Path
    from types import TracebackType

#: ``PRAGMA application_id`` of a snapshot store: ASCII ``SDS1``.
SNAPSHOT_APPLICATION_ID: Final = 1396986673
#: ``PRAGMA user_version`` of the schema this release writes.
SNAPSHOT_SCHEMA_VERSION: Final = 2
#: The schema versions this release reads: 1 lacks only ``files.exact_times``.
READABLE_SNAPSHOT_SCHEMA_VERSIONS: Final = frozenset({1, 2})

_FORMAT_NAME: Final = "sdsnap"
_KEY_SEPARATOR: Final = "\x1f"
_PRIMARY_KEY_CONFLICT: Final = "SQLITE_CONSTRAINT_PRIMARYKEY"

_SCHEMA: Final = """
PRAGMA application_id = 1396986673;
PRAGMA user_version = 2;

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
    name_key TEXT,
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
    PRIMARY KEY (root_id, match_key)
) WITHOUT ROWID;
"""

_INSERT_ROOT: Final = (
    "INSERT INTO roots (label, source_kind, os_path, fs_type, case_insensitive, capabilities) VALUES (?, ?, ?, ?, ?, ?)"
)
_SELECT_CASE: Final = "SELECT case_insensitive FROM roots WHERE root_id = ?"
_INSERT_FILE: Final = (
    "INSERT INTO files (root_id, match_key, rel_path, kind, size, mode, uid, gid, owner, grp, "
    "win_attributes, reparse_tag, link_target, file_id, name_key, nlink, mtime_ns, ctime_ns, atime_ns, "
    "birth_ns, acl_hash, acl_text, exe_type, signature, hash_state, content_hash, text_content, error, "
    "exact_times) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_SELECT_OCCUPANT: Final = "SELECT rel_path, file_id, name_key FROM files WHERE root_id = ? AND match_key = ?"
_REKEY: Final = "UPDATE files SET match_key = ? WHERE root_id = ? AND match_key = ?"
_INSERT_META: Final = "INSERT INTO meta (key, value) VALUES (?, ?)"
_UPDATE_COUNTERS: Final = (
    "UPDATE roots SET "
    "entries = (SELECT COUNT(*) FROM files WHERE files.root_id = roots.root_id), "
    "errors = (SELECT COUNT(*) FROM files WHERE files.root_id = roots.root_id AND files.error IS NOT NULL)"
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
    "files.signature, files.hash_state, files.content_hash, files.error, {exact} AS exact_times "
    "FROM files LEFT JOIN roots ON roots.root_id = files.root_id "
    "ORDER BY roots.label, files.match_key"
)
_SELECT_FILES_OF_LABEL: Final = (
    "SELECT roots.label AS stored_label, files.match_key, files.rel_path, files.kind, files.size, files.mode, "
    "files.uid, files.gid, files.owner, files.grp, files.win_attributes, files.reparse_tag, files.link_target, "
    "files.file_id, files.name_key, files.nlink, files.mtime_ns, files.ctime_ns, files.atime_ns, "
    "files.birth_ns, files.acl_hash, files.acl_text, files.exe_type, files.signature, files.hash_state, "
    "files.content_hash, files.error, {exact} AS exact_times "
    "FROM files JOIN roots ON roots.root_id = files.root_id WHERE roots.label = ? "
    "ORDER BY roots.label, files.match_key"
)
_SELECT_ROOT_FILES: Final = (
    "SELECT match_key, rel_path, kind, size, mode, uid, gid, owner, grp, win_attributes, reparse_tag, "
    "link_target, file_id, name_key, nlink, mtime_ns, ctime_ns, atime_ns, birth_ns, acl_hash, acl_text, "
    "exe_type, signature, hash_state, content_hash, error, {exact} AS exact_times "
    "FROM files WHERE root_id = ? ORDER BY match_key"
)
#: What the selects read as ``exact_times`` per schema version: schema 1 has no such column.
_EXACT_TIMES_COLUMN: Final = MappingProxyType({1: "NULL", 2: "files.exact_times"})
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
_SELECT_ROOT_ID_BELOW: Final = "SELECT root_id FROM files WHERE root_id < ? LIMIT 1"
_SELECT_ROOT_ID_BETWEEN: Final = "SELECT root_id FROM files WHERE root_id > ? AND root_id < ? LIMIT 1"
_SELECT_ROOT_ID_ABOVE: Final = "SELECT root_id FROM files WHERE root_id > ? LIMIT 1"
_SELECT_ANY_ROOT_ID: Final = "SELECT root_id FROM files LIMIT 1"


@dataclass(frozen=True, slots=True, kw_only=True)
class _Rank:
    """The stored identity of one entry, which decides who keeps a contested key."""

    rel_path: str
    file_id: str | None
    name_key: str | None

    def order(self) -> tuple[str, str, str]:
        """Order among all entries sharing one ``match_key``."""
        return (self.rel_path, self.file_id or "", self.name_key or "")

    def sibling_order(self) -> tuple[str, str]:
        """Order among the losers sharing one ``rel_path``."""
        return (self.file_id or "", self.name_key or "")

    def single_key(self, base: str) -> str:
        """The key of the smallest loser with this ``rel_path``."""
        return base + _KEY_SEPARATOR + self.rel_path

    def double_key(self, base: str) -> str:
        """The key of every other loser with this ``rel_path``."""
        key = self.single_key(base) + _KEY_SEPARATOR + (self.file_id or "")
        if self.name_key is not None:
            key += _KEY_SEPARATOR + self.name_key
        return key


def _rank_of(record: FileRecord) -> _Rank:
    """The rank of *record* in its stored (``safe_text``) form."""
    return _Rank(
        rel_path=safe_text(record.rel_path),
        file_id=None if record.file_id is None else safe_text(record.file_id),
        name_key=None if record.name_key is None else safe_text(record.name_key),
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
        record.name_key,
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

        Raises:
            StoreAccessError: A record cannot be written, or *root_id* was never added.
        """
        connection = self._open()
        try:
            case_insensitive = self._case_insensitive(connection, root_id)
            for record in records:
                rank = _rank_of(record)
                base = match_key(rank.rel_path, case_insensitive=case_insensitive)
                self._place(connection, root_id, base, rank, _file_values(record))
            connection.commit()
        except sqlite3.Error as exc:
            raise store_error(exc, self._partial) from exc
        except OverflowError as exc:
            # Binding an integer beyond 64 bits raises this, not a sqlite3.Error. Times beyond
            # 64 bits are stored as a bound plus their exact text, so only another integer
            # field (a size, a mode) from another producer of records can get here.
            raise StoreAccessError(f"{self._partial}: cannot access the store: {exc}") from exc

    def _case_insensitive(self, connection: sqlite3.Connection, root_id: int) -> bool:
        row = connection.execute(_SELECT_CASE, (root_id,)).fetchone()
        if row is None:
            raise StoreAccessError(f"{self._partial}: root {root_id} was never added")
        return bool(row[0])

    def _place(
        self, connection: sqlite3.Connection, root_id: int, base: str, rank: _Rank, values: tuple[object, ...]
    ) -> None:
        """Insert a new entry under the plain key, or under the key its rank earns."""
        if _try_insert(connection, root_id, base, values):
            return
        occupant = _occupant(connection, root_id, base)
        if rank.order() < occupant.order():
            _demote(connection, root_id, base, occupant)
            _insert(connection, root_id, base, values)
            return
        single = rank.single_key(base)
        if _try_insert(connection, root_id, single, values):
            return
        holder = _occupant(connection, root_id, single)
        if rank.sibling_order() < holder.sibling_order():
            _rekey(connection, root_id, single, holder.double_key(base))
            _insert(connection, root_id, single, values)
            return
        _insert(connection, root_id, rank.double_key(base), values)

    def finish(self, meta: SnapshotMeta) -> None:
        """Write *meta* and the root counters, close the file and rename it onto the output.

        Without ``force`` a file that appeared at the output after :func:`create_snapshot`
        checked it is not replaced (see :func:`~sysdelta.adapters.store.connection.put_in_place`).
        Once the rename is attempted the partial file is no longer this writer's to delete: a
        refused or failed rename keeps the finished snapshot there and names it in the error,
        and :meth:`abort` then leaves it. A failure before that (writing the meta) leaves the
        partial file to :meth:`abort`, which deletes it.

        Raises:
            OutputExistsError: ``force`` is not set and a file appeared at the output; the
                message names the kept partial file.
            StoreAccessError: The file cannot be written, or cannot be renamed (then the message
                names the kept partial file).
        """
        connection = self._open()
        try:
            connection.executemany(_INSERT_META, _meta_rows(meta))
            connection.execute(_UPDATE_COUNTERS)
            connection.commit()
        except sqlite3.Error as exc:
            raise store_error(exc, self._partial) from exc
        connection.close()
        self._connection = None
        self._handed_over = True
        put_in_place(self._partial, self._output, what="snapshot")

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


def _try_insert(connection: sqlite3.Connection, root_id: int, key: str, values: tuple[object, ...]) -> bool:
    """Insert under *key*; False when another entry of the root already holds it."""
    try:
        _insert(connection, root_id, key, values)
    except sqlite3.IntegrityError as exc:
        if getattr(exc, "sqlite_errorname", None) == _PRIMARY_KEY_CONFLICT:
            return False
        raise
    return True


def _insert(connection: sqlite3.Connection, root_id: int, key: str, values: tuple[object, ...]) -> None:
    connection.execute(_INSERT_FILE, (root_id, bindable(key), *values))


def _occupant(connection: sqlite3.Connection, root_id: int, key: str) -> _Rank:
    """The rank of the stored entry holding *key* (the key is known to be taken)."""
    row = connection.execute(_SELECT_OCCUPANT, (root_id, bindable(key))).fetchone()
    return _Rank(rel_path=row[0], file_id=row[1], name_key=row[2])


def _rekey(connection: sqlite3.Connection, root_id: int, old: str, new: str) -> None:
    connection.execute(_REKEY, (bindable(new), root_id, bindable(old)))


def _demote(connection: sqlite3.Connection, root_id: int, base: str, occupant: _Rank) -> None:
    """Move the entry holding the plain key *base* to the key it earns as a loser."""
    single = occupant.single_key(base)
    row = connection.execute(_SELECT_OCCUPANT, (root_id, bindable(single))).fetchone()
    if row is None:
        _rekey(connection, root_id, base, single)
        return
    holder = _Rank(rel_path=row[0], file_id=row[1], name_key=row[2])
    if occupant.sibling_order() < holder.sibling_order():
        _rekey(connection, root_id, single, holder.double_key(base))
        _rekey(connection, root_id, base, single)
        return
    _rekey(connection, root_id, base, occupant.double_key(base))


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
        name_key=_optional_text(row["name_key"]),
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

    def __init__(self, connection: sqlite3.Connection, *, path: Path, meta: SnapshotMeta, schema_version: int) -> None:
        """Take over an open, already validated read-only *connection* to *path* of *schema_version*."""
        self._connection = connection
        self._path = path
        self._exact_times = _EXACT_TIMES_COLUMN[schema_version]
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
        """Yield ``(root label, record)`` ordered by root label, then ``match_key``.

        Kept text is not read: every record has ``text_content`` None.

        Args:
            label: Only the entries of the root with this label; None for every root.

        Raises:
            StoreFormatError: A row holds a value it cannot hold.
            StoreAccessError: The file cannot be read.
        """
        if label is None:
            rows = self._rows(_SELECT_FILES.format(exact=self._exact_times), ())
        else:
            rows = self._rows(_SELECT_FILES_OF_LABEL.format(exact=self._exact_times), (bindable(label),))
        for row in rows:
            stored_label = row["stored_label"]
            if stored_label is None:
                raise _no_roots_row(self._path, row["root_id"])
            yield _text(stored_label), self._decode(row)

    def root_files(self, root_id: int) -> Iterator[tuple[str, FileRecord]]:
        """Yield ``(stored match_key, record)`` of one root in ascending ``match_key`` order.

        Kept text is not read: every record has ``text_content`` None.

        The stored key carries any collision suffix; it is read, never recomputed.

        Raises:
            StoreFormatError: A row holds a value it cannot hold.
            StoreAccessError: The file cannot be read.
        """
        for row in self._rows(_SELECT_ROOT_FILES.format(exact=self._exact_times), (root_id,)):
            yield _text(row["match_key"]), self._decode(row)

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


def _validated_schema_version(connection: sqlite3.Connection, path: Path) -> int:
    """The schema version of the snapshot store at *path*, refused unless this release reads it."""
    application_id, user_version = read_identity(connection, path)
    if application_id != SNAPSHOT_APPLICATION_ID:
        raise StoreFormatError(f"{path}: not a sysdelta snapshot")
    if user_version not in READABLE_SNAPSHOT_SCHEMA_VERSIONS:
        readable = " or ".join(str(version) for version in sorted(READABLE_SNAPSHOT_SCHEMA_VERSIONS))
        raise SchemaVersionError(
            f"{path}: snapshot schema version {user_version} is not supported (expected {readable})"
        )
    return user_version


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
        schema_version = _validated_schema_version(connection, path)
        meta = _read_meta(connection, path)
    except SysdeltaError:
        connection.close()
        raise
    return SnapshotReader(connection, path=path, meta=meta, schema_version=schema_version)


__all__ = [
    "PARTIAL_SUFFIX",
    "READABLE_SNAPSHOT_SCHEMA_VERSIONS",
    "SNAPSHOT_APPLICATION_ID",
    "SNAPSHOT_SCHEMA_VERSION",
    "SnapshotReader",
    "SnapshotWriter",
    "create_snapshot",
    "open_snapshot",
]
