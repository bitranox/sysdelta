r"""Reads a ``.sddiff`` for the ``procmon`` command: its time, its computers, its roots and its changes.

The changes come one at a time, in the order the diff numbers them, so memory does not grow with their number.
Every cell is checked: the file may have been damaged or written by another program.

Example:
    >>> hasattr(open_changes, "__call__")
    True
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final, cast

from ...application.models import DiffRootPaths
from ...domain.enums import RegistryEntryKind
from ...domain.errors import StoreFormatError
from ...domain.paths import display_path
from ...domain.procmon_paths import ChangeRow
from ...domain.registry import full_key_path
from .change_cells import (
    category_cell,
    changed_cell,
    check_diff_version,
    flag_cell,
    optional_kind_cell,
    optional_text_cell,
    text_cell,
)
from .connection import fetched_rows, open_reader, read_identity, store_error
from .diff import DIFF_APPLICATION_ID

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator, Mapping
    from pathlib import Path

_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
#: Times are stored in whole microseconds, so an event in the last one is still between the snapshots.
_REST_OF_THE_MICROSECOND_NS: Final = 999

_CHANGES: Final = """
SELECT change_id, root, rel_path, old_rel_path, path, category, noise, volatile, changed, old_kind, new_kind, value_name
FROM changes ORDER BY change_id
"""
_REGISTRY_KINDS: Final = frozenset(kind.value for kind in RegistryEntryKind)


def _time_ns(text: str) -> int | None:
    """Return the nanoseconds since 1970 of a time a snapshot holds, None when it is none."""
    try:
        moment = datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
    except ValueError:
        return None
    return (moment - _EPOCH) // timedelta(microseconds=1) * 1000


def _window(old: Mapping[str, str], new: Mapping[str, str]) -> tuple[int, int] | None:
    start, end = _time_ns(old["started_utc"]), _time_ns(new["finished_utc"])
    return None if start is None or end is None else (start, end + _REST_OF_THE_MICROSECOND_NS)


def _snapshot_facts(connection: sqlite3.Connection, key: str, path: Path) -> dict[str, str]:
    """Return what the diff says about one of its snapshots."""
    row = connection.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    try:
        facts: object = json.loads(row["value"]) if row is not None else None
    except (TypeError, ValueError, RecursionError):
        facts = None
    known = cast("dict[str, object]", facts) if isinstance(facts, dict) else {}
    texts = {name: known.get(name) for name in ("host", "started_utc", "finished_utc")}
    found = {name: text for name, text in texts.items() if isinstance(text, str)}
    if len(found) != len(texts):
        raise StoreFormatError(f"{path}: invalid diff metadata: {key} is not readable")
    return found


def _registry_labels(connection: sqlite3.Connection) -> set[str]:
    """Return the roots that hold keys or values. A hive read from a file can have any name."""
    rows = connection.execute(
        "SELECT DISTINCT root FROM changes WHERE old_kind IN ('key', 'value') OR new_kind IN ('key', 'value')"
    )
    return {row["root"] for row in rows}


def _roots(connection: sqlite3.Connection, path: Path) -> tuple[DiffRootPaths, ...]:
    hives = _registry_labels(connection)
    rows = connection.execute("SELECT label, old_os_path, new_os_path, case_insensitive FROM roots ORDER BY label")
    roots: list[DiffRootPaths] = []
    for row in rows:
        label = text_cell(row["label"], "label", path)
        roots.append(
            DiffRootPaths(
                label=label,
                old_os_path=optional_text_cell(row["old_os_path"], "old_os_path", path),
                new_os_path=optional_text_cell(row["new_os_path"], "new_os_path", path),
                case_insensitive=bool(flag_cell(row["case_insensitive"], "case_insensitive", path)),
                # No label of a folder holds a backslash, and every hive of a running Windows has one.
                is_registry="\\" in label or label in hives,
            )
        )
    return tuple(roots)


class _OpenDiff:
    """The :class:`~sysdelta.application.ports.DiffReading` of an open connection."""

    def __init__(self, connection: sqlite3.Connection, path: Path) -> None:
        self._connection = connection
        self._path = path
        old, new = (_snapshot_facts(connection, key, path) for key in ("old_snapshot", "new_snapshot"))
        self.window_ns = _window(old, new)
        self.hosts = (old["host"], new["host"])
        self.roots = _roots(connection, path)
        self._by_label = {root.label: root for root in self.roots}
        self._reading: Generator[ChangeRow] | None = None

    def changes(self) -> Iterator[ChangeRow]:
        self.close()
        self._reading = self._rows()
        return self._reading

    def close(self) -> None:
        """End the reading in progress. A generator an exception keeps alive must not outlive the connection."""
        if self._reading is not None:
            self._reading.close()

    def _rows(self) -> Generator[ChangeRow]:
        try:
            cursor = self._connection.execute(_CHANGES)
        except sqlite3.Error as exc:
            raise store_error(exc, self._path) from exc
        with closing(cursor):
            for stored in fetched_rows(cursor, self._path):
                yield self._row(stored)

    def _row(self, stored: sqlite3.Row) -> ChangeRow:
        path = self._path
        root = self._by_label.get(stored["root"])
        if root is None:
            raise StoreFormatError(f"{path}: invalid change row: its root is not in the diff")
        kinds = [optional_kind_cell(stored[name], name, path) for name in ("old_kind", "new_kind")]
        shown = text_cell(stored["path"], "path", path)
        old_path = None if None in kinds else self._old_path(stored, root)
        return ChangeRow(
            change_id=stored["change_id"],
            root=root.label,
            path=shown,
            value_name=optional_text_cell(stored["value_name"], "value_name", path),
            category=category_cell(stored["category"], path),
            noise=bool(flag_cell(stored["noise"], "noise", path)),
            volatile=bool(flag_cell(stored["volatile"], "volatile", path)),
            changed=tuple(changed_cell(stored["changed"], path)),
            is_registry=any(kind in _REGISTRY_KINDS for kind in kinds),
            old_path=None if old_path == shown else old_path,
        )

    def _old_path(self, stored: sqlite3.Row, root: DiffRootPaths) -> str:
        """The full path the entry of both sides had in the old snapshot."""
        rel_path = text_cell(stored["rel_path"], "rel_path", self._path)
        old = optional_text_cell(stored["old_rel_path"], "old_rel_path", self._path)
        old = rel_path if old is None else old
        if root.is_registry:
            return full_key_path(root.label, old)
        return display_path(root.old_os_path or root.new_os_path or "", old)


@contextmanager
def open_changes(path: Path) -> Generator[_OpenDiff]:
    """Open the diff at *path* read-only; it is closed when the block ends.

    Args:
        path: Absolute path of a ``.sddiff`` file; the name does not matter.

    Yields:
        The diff (a :class:`~sysdelta.application.ports.DiffReading`).

    Raises:
        StoreFormatError: The file is no diff, or its metadata cannot be read.
        SchemaVersionError: Another version of sysdelta wrote it.
        StoreAccessError: It cannot be opened or read.
    """
    with closing(open_reader(path)) as connection:
        application_id, user_version = read_identity(connection, path)
        if application_id != DIFF_APPLICATION_ID:
            raise StoreFormatError(f"{path}: not a sysdelta diff")
        check_diff_version(user_version, path)
        connection.row_factory = sqlite3.Row
        try:
            diff = _OpenDiff(connection, path)
        except sqlite3.Error as exc:
            raise store_error(exc, path) from exc
        with closing(diff):
            yield diff


__all__ = ["open_changes"]
