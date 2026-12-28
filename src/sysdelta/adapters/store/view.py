"""Read a finished store, snapshot, diff or result of ``procmon``, as rows of the pinned column lists.

:func:`open_store` opens a file read-only and tells its kind from ``PRAGMA application_id``,
never from its name. The view streams rows from a cursor: memory holds one row at a time,
whatever the size of the store.

Which rows a :class:`~sysdelta.application.models.RowQuery` keeps is told in
:mod:`~sysdelta.adapters.store.change_rows`; of a snapshot only ``path_glob`` and ``all_rows`` count.

A diff change row whose root has no ``roots`` row raises
:class:`~sysdelta.domain.errors.StoreFormatError` when the stream reaches it. The view of a result is in
:mod:`~sysdelta.adapters.store.procmon_view`.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from functools import partial
from typing import TYPE_CHECKING, Final, cast

from ...application.models import SNAPSHOT_COLUMNS
from ...domain.enums import HashState, StoreKind
from ...domain.errors import StoreFormatError
from ...domain.paths import display_path
from ...domain.registry import full_key_path
from .change_cells import (
    category_cell,
    changed_cell,
    check_diff_version,
    flag_cell,
    optional_int_cell,
    optional_kind_cell,
    optional_text_cell,
    require_root,
    text_cell,
)
from .change_rows import ChangeFilter, ChangeView, PathMatcher, selected_rows
from .connection import open_reader, read_identity
from .diff import DIFF_APPLICATION_ID
from .procmon import PROCMON_APPLICATION_ID
from .procmon_view import open_result
from .registry_cells import registry_cells
from .snapshot import SNAPSHOT_APPLICATION_ID, open_snapshot

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator, Mapping
    from pathlib import Path

    from ...application.models import RowQuery, StoredRoot
    from ...application.ports import ProcmonView, StoreView
    from ...domain.enums import DiffCategory
    from ...domain.records import FileRecord, RootInfo
    from ...domain.registry_changes import RegistryRow
    from .change_rows import Row
    from .snapshot import SnapshotReader

_SELECT_CHANGES: Final = (
    "SELECT changes.root, changes.path, changes.rel_path, changes.old_rel_path, changes.category, "
    "changes.noise, changes.volatile, changes.changed, "
    "changes.old_kind, changes.new_kind, changes.old_size, changes.new_size, "
    "changes.old_mtime_ns, changes.new_mtime_ns, changes.old_hash, changes.new_hash, "
    "changes.value_name, changes.old_value_name, changes.old_type, changes.new_type, "
    "changes.old_data, changes.new_data, "
    "roots.label AS root_label, roots.case_insensitive AS root_case_insensitive "
    "FROM changes LEFT JOIN roots ON roots.label = changes.root "
    "ORDER BY changes.change_id"
)


def _snapshot_row(info: RootInfo, record: FileRecord) -> Row:
    """The cells a filesystem entry has of one snapshot row."""
    return {
        "root": info.label,
        "path": display_path(info.os_path, record.rel_path),
        "rel_path": record.rel_path,
        "kind": record.kind.value,
        "size": record.size,
        "mode": record.mode,
        "uid": record.uid,
        "gid": record.gid,
        "owner": record.owner,
        "group": record.group,
        "win_attributes": record.win_attributes,
        "reparse_tag": record.reparse_tag,
        "link_target": record.link_target,
        "file_id": record.file_id,
        "nlink": record.nlink,
        "mtime_ns": record.mtime_ns,
        "ctime_ns": record.ctime_ns,
        "atime_ns": record.atime_ns,
        "birth_ns": record.birth_ns,
        "acl_hash": record.acl_hash,
        "acl_text": record.acl_text,
        "exe_type": None if record.exe_type is None else record.exe_type.value,
        "signature": record.signature,
        "hash_state": record.hash_state.value,
        "content_hash": record.content_hash,
        "error": record.error,
    }


def _registry_row(info: RootInfo, stored: RegistryRow) -> Row:
    """The cells a registry key or value has of one snapshot row; the others are None."""
    cells = registry_cells(stored)
    hashed = cells.data_hash is not None
    return {
        "root": info.label,
        "path": full_key_path(info.label, stored.path),
        "rel_path": stored.path,
        "kind": cells.kind.value,
        "size": cells.size,
        "mtime_ns": cells.mtime_ns,
        "hash_state": (HashState.HASHED if hashed else HashState.NOT_APPLICABLE).value,
        "content_hash": cells.data_hash,
        "error": cells.error,
        "value_name": cells.value_name,
        "value_type": cells.value_type,
        "data": cells.data,
    }


def _root_rows(reader: SnapshotReader, root: StoredRoot) -> Generator[Row]:
    """The rows of one root in the store's order; closing it closes the reader's row generators too."""
    info = root.info
    if info.source_kind.is_registry:
        for stored in reader.registry_rows(root.root_id):
            yield _whole(_registry_row(info, stored))
    else:
        for _key, record in reader.root_files(root.root_id):
            yield _whole(_snapshot_row(info, record))


def _whole(cells: Row) -> Row:
    """*cells* as a row with every one of ``SNAPSHOT_COLUMNS``, in that order."""
    return {column: cells.get(column) for column in SNAPSHOT_COLUMNS}


class _SnapshotView:
    """Rows of a snapshot store, ordered by root label, then ``match_key``."""

    def __init__(self, reader: SnapshotReader) -> None:
        self._reader = reader
        self._roots = sorted(reader.roots(), key=lambda root: root.info.label)
        self._streams: list[Generator[Row]] = []

    @property
    def kind(self) -> StoreKind:
        return StoreKind.SNAPSHOT

    def result_facts(self) -> None:
        return None

    def rows(self, query: RowQuery) -> Iterator[Mapping[str, object]]:
        stream = self._stream(query)
        self._streams.append(stream)
        return stream

    def _stream(self, query: RowQuery) -> Generator[Row]:
        matcher = PathMatcher(None if query.all_rows else query.path_glob)
        for root in self._roots:
            rows = _root_rows(self._reader, root)
            try:
                for row in rows:
                    if matcher.matches(cast("str", row["path"]), case_insensitive=root.info.case_insensitive):
                        yield row
            finally:
                # Close the cursor's generator while the connection is still open.
                rows.close()

    def close(self) -> None:
        for stream in self._streams:
            stream.close()
        self._streams.clear()
        self._reader.close()


def _decode(stored: sqlite3.Row, path: Path) -> tuple[Row, DiffCategory]:
    """Check every column of one change row; ``StoreFormatError`` names the first bad one."""
    category = category_cell(stored["category"], path)
    row: Row = {
        "root": text_cell(stored["root"], "root", path),
        "path": text_cell(stored["path"], "path", path),
        "rel_path": text_cell(stored["rel_path"], "rel_path", path),
        "old_rel_path": optional_text_cell(stored["old_rel_path"], "old_rel_path", path),
        "category": category.value,
        "noise": flag_cell(stored["noise"], "noise", path),
        "volatile": flag_cell(stored["volatile"], "volatile", path),
        "changed": changed_cell(stored["changed"], path),
        "old_kind": optional_kind_cell(stored["old_kind"], "old_kind", path),
        "new_kind": optional_kind_cell(stored["new_kind"], "new_kind", path),
        "old_size": optional_int_cell(stored["old_size"], "old_size", path),
        "new_size": optional_int_cell(stored["new_size"], "new_size", path),
        "old_mtime_ns": optional_int_cell(stored["old_mtime_ns"], "old_mtime_ns", path),
        "new_mtime_ns": optional_int_cell(stored["new_mtime_ns"], "new_mtime_ns", path),
        "old_hash": optional_text_cell(stored["old_hash"], "old_hash", path),
        "new_hash": optional_text_cell(stored["new_hash"], "new_hash", path),
        "value_name": optional_text_cell(stored["value_name"], "value_name", path),
        "old_value_name": optional_text_cell(stored["old_value_name"], "old_value_name", path),
        "old_type": optional_text_cell(stored["old_type"], "old_type", path),
        "new_type": optional_text_cell(stored["new_type"], "new_type", path),
        "old_data": optional_text_cell(stored["old_data"], "old_data", path),
        "new_data": optional_text_cell(stored["new_data"], "new_data", path),
    }
    return row, category


def _diff_rows(connection: sqlite3.Connection, path: Path, query: RowQuery) -> Generator[Row]:
    """The rows of the open diff *path* that *query* keeps, ordered by ``change_id``."""
    keep = ChangeFilter(query)
    with closing(selected_rows(connection, _SELECT_CHANGES, path)) as changes:
        for stored in changes:
            row, category = _decode(stored, path)
            require_root(stored, path)
            if keep.keeps(row, category, case_insensitive=bool(stored["root_case_insensitive"])):
                yield row


def _open_diff(connection: sqlite3.Connection, path: Path, user_version: int) -> StoreView:
    try:
        check_diff_version(user_version, path)
    except BaseException:
        connection.close()
        raise
    connection.row_factory = sqlite3.Row
    return ChangeView(StoreKind.DIFF, connection, partial(_diff_rows, connection, path))


def open_store(path: Path) -> StoreView:
    """Open the store file at the absolute *path* read-only, as the view of its kind.

    Args:
        path: Absolute path of a ``.sdsnap``, ``.sddiff`` or ``.sdproc`` file; the name does not matter.

    Returns:
        The view; call ``close()`` when done.

    Raises:
        StoreFormatError: The file is not a SQLite database, not a sysdelta store, or a
            snapshot with invalid metadata; the message names *path*.
        SchemaVersionError: The store's schema version is not supported.
        StoreAccessError: The file cannot be opened or read.
    """
    connection = open_reader(path)
    try:
        application_id, user_version = read_identity(connection, path)
    except BaseException:
        connection.close()
        raise
    if application_id == DIFF_APPLICATION_ID:
        return _open_diff(connection, path, user_version)
    if application_id == PROCMON_APPLICATION_ID:
        return open_result(connection, path, user_version)
    connection.close()
    if application_id != SNAPSHOT_APPLICATION_ID:
        raise StoreFormatError(f"{path}: not a sysdelta store (neither a snapshot nor a diff nor a result of procmon)")
    reader = open_snapshot(path)
    try:
        return _SnapshotView(reader)
    except BaseException:
        reader.close()
        raise


def open_procmon_result(path: Path) -> ProcmonView:
    """Open the result of ``procmon`` at the absolute *path* read-only.

    Args:
        path: Absolute path of a ``.sdproc`` file; the name does not matter.

    Returns:
        The view; call ``close()`` when done.

    Raises:
        StoreFormatError: The file is not a SQLite database or not a result of ``procmon``.
        SchemaVersionError: Its schema version is not supported.
        StoreAccessError: The file cannot be opened or read.
    """
    connection = open_reader(path)
    try:
        application_id, user_version = read_identity(connection, path)
        if application_id != PROCMON_APPLICATION_ID:
            raise StoreFormatError(f"{path}: not a result of procmon")
    except BaseException:
        connection.close()
        raise
    return open_result(connection, path, user_version)


__all__ = ["open_procmon_result", "open_store"]
