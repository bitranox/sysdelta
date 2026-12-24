"""The registry tables of a snapshot store: their schema, writing them and reading them back in order."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, TypeVar

from ...domain.registry import (
    RegistryKeyFailure,
    RegistryKeyRecord,
    RegistryValueRecord,
    registry_match_key,
)
from ...domain.registry_changes import RegistryRow

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Iterable, Iterator

    from ...domain.registry import RegistryItem

#: ``last_write`` is an unsigned 64-bit Windows time kept in a signed column: from 2**63 on it is negative there.
REGISTRY_SCHEMA: Final = """
CREATE TABLE registry_keys (
    key_id INTEGER PRIMARY KEY,
    root_id INTEGER NOT NULL REFERENCES roots(root_id),
    match_key TEXT NOT NULL,
    path TEXT NOT NULL,
    last_write INTEGER,
    error TEXT,
    unread INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX registry_keys_order ON registry_keys (root_id, match_key, path);

CREATE TABLE registry_values (
    key_id INTEGER NOT NULL REFERENCES registry_keys(key_id),
    match_key TEXT NOT NULL,
    seq INTEGER NOT NULL,
    name TEXT NOT NULL,
    reg_type INTEGER NOT NULL,
    size INTEGER NOT NULL,
    data BLOB,
    data_hash BLOB NOT NULL,
    PRIMARY KEY (key_id, match_key, seq)
) WITHOUT ROWID;
"""

_INSERT_KEY: Final = (
    "INSERT INTO registry_keys (key_id, root_id, match_key, path, last_write, error, unread) "
    "VALUES (?, ?, ?, ?, ?, ?, ?)"
)
_INSERT_VALUE: Final = (
    "INSERT INTO registry_values (key_id, match_key, seq, name, reg_type, size, data, data_hash) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
)
#: The first error stays; once a key is unread it stays unread.
_NOTE_FAILURE: Final = (
    "UPDATE registry_keys SET error = COALESCE(error, ?), unread = MAX(unread, ?) WHERE key_id = ? AND root_id = ?"
)
_SELECT_LAST_KEY_ID: Final = "SELECT COALESCE(MAX(key_id), 0) FROM registry_keys"
_SELECT_KEYS: Final = (
    "SELECT key_id, match_key, path, last_write, error, unread FROM registry_keys "
    "WHERE root_id = ? ORDER BY match_key, path, key_id"
)
#: The values of every key of one name together: a damaged hive can hold two such keys, and they pair as one.
_SELECT_VALUES: Final = (
    "SELECT k.key_id, k.path, v.match_key, v.name, v.reg_type, v.size, v.data, v.data_hash "
    "FROM registry_keys AS k JOIN registry_values AS v ON v.key_id = k.key_id "
    "WHERE k.root_id = ? AND k.match_key = ? ORDER BY v.match_key, k.path, v.name, v.seq"
)
_T = TypeVar("_T")
_UNSIGNED_64: Final = 1 << 64
_SIGNED_64_END: Final = 1 << 63
_TYPE_END: Final = 1 << 32


class RegistryTableWriter:
    """Stores the registry items of a snapshot; the roots come one after the other."""

    def __init__(self) -> None:
        """Start before the first root."""
        self._root_id: int | None = None
        self._base = 0
        self._seq = 0

    def add(self, connection: sqlite3.Connection, root_id: int, items: Iterable[RegistryItem]) -> None:
        """Store *items* of root *root_id*, in the order the walk yielded them.

        Args:
            connection: The open store; the caller commits.
            root_id: The root they belong to.
            items: Each key before what belongs to it.
        """
        if root_id != self._root_id:
            self._base = 1 + connection.execute(_SELECT_LAST_KEY_ID).fetchone()[0]
            self._root_id = root_id
        for item in items:
            key_id = self._base + item.key_no
            match item:
                case RegistryValueRecord():
                    self._seq += 1
                    connection.execute(_INSERT_VALUE, _value_values(item, key_id=key_id, seq=self._seq))
                case RegistryKeyRecord():
                    self._seq = 0
                    connection.execute(_INSERT_KEY, _key_values(item, key_id=key_id, root_id=root_id))
                case RegistryKeyFailure():
                    connection.execute(_NOTE_FAILURE, (item.error, int(item.unread), key_id, root_id))


def _key_values(record: RegistryKeyRecord, *, key_id: int, root_id: int) -> tuple[object, ...]:
    last_write = record.last_write
    if last_write is not None and last_write >= _SIGNED_64_END:
        last_write -= _UNSIGNED_64
    match_key = registry_match_key(record.path)
    return key_id, root_id, match_key, record.path, last_write, record.error, int(record.unread)


def _value_values(record: RegistryValueRecord, *, key_id: int, seq: int) -> tuple[object, ...]:
    match_key = registry_match_key(record.name)
    data = (record.reg_type, record.size, record.data, record.data_hash)
    return key_id, match_key, seq, record.name, *data


def _checked(value: object, kind: type[_T], what: str) -> _T:
    if not isinstance(value, kind):
        msg = f"{what} is {type(value).__name__}, not {kind.__name__}"
        raise ValueError(msg)
    return value


def _optional(value: object, kind: type[_T], what: str) -> _T | None:
    return None if value is None else _checked(value, kind, what)


def _in_order(match_key: object, text: str) -> str:
    """Return the stored *match_key* of *text*, refusing another one: the rows would come in a wrong order."""
    if match_key != registry_match_key(text):
        msg = f"the match key of {text!r} is not its own"
        raise ValueError(msg)
    return registry_match_key(text)


def _key_row(row: sqlite3.Row) -> tuple[str, RegistryRow]:
    path = _checked(row["path"], str, "path")
    last_write = _optional(row["last_write"], int, "last_write")
    record = RegistryKeyRecord(
        key_no=_checked(row["key_id"], int, "key_id"),
        path=path,
        last_write=None if last_write is None else last_write % _UNSIGNED_64,
        error=_optional(row["error"], str, "error"),
        unread=bool(_checked(row["unread"], int, "unread")),
    )
    return _in_order(row["match_key"], path), RegistryRow(path=path, record=record)


def _value_row(row: sqlite3.Row) -> RegistryRow:
    name = _checked(row["name"], str, "name")
    _in_order(row["match_key"], name)
    reg_type, size = _checked(row["reg_type"], int, "reg_type"), _checked(row["size"], int, "size")
    if not 0 <= reg_type < _TYPE_END or size < 0:
        msg = f"reg_type {reg_type} or size {size} is out of range"
        raise ValueError(msg)
    record = RegistryValueRecord(
        key_no=_checked(row["key_id"], int, "key_id"),
        name=name,
        reg_type=reg_type,
        size=size,
        data=_optional(row["data"], bytes, "data"),
        data_hash=_checked(row["data_hash"], bytes, "data_hash"),
    )
    return RegistryRow(path=_checked(row["path"], str, "path"), record=record)


def registry_rows(
    select: Callable[[str, tuple[object, ...]], Iterator[sqlite3.Row]], root_id: int
) -> Iterator[RegistryRow]:
    """Yield the keys and values of one root in :func:`~sysdelta.domain.registry_changes.row_order`.

    Args:
        select: Runs a query and yields its rows one at a time.
        root_id: The root.

    Yields:
        Each key, then its values; one row is held at a time.

    Raises:
        ValueError: A row holds a value it cannot hold.
    """
    current: str | None = None
    for row in select(_SELECT_KEYS, (root_id,)):
        match_key, key = _key_row(row)
        if current is not None and match_key != current:
            yield from map(_value_row, select(_SELECT_VALUES, (root_id, current)))
        current = match_key
        yield key
    if current is not None:
        yield from map(_value_row, select(_SELECT_VALUES, (root_id, current)))


__all__ = ["REGISTRY_SCHEMA", "RegistryTableWriter", "registry_rows"]
