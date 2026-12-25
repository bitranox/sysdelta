r"""Read a finished store, snapshot or diff, as rows of the pinned column lists.

:func:`open_store` opens a file read-only and tells its kind from ``PRAGMA application_id``,
never from its name. The view streams rows from a cursor: memory holds one row at a time,
whatever the size of the store.

Filtering (:class:`~sysdelta.application.models.RowQuery`):

* a diff row is visible by the rule of :func:`~sysdelta.domain.classify.summarise` under
  ``include``, and must be of one of ``categories`` when that set is not empty;
* ``path_glob`` is matched with :func:`fnmatch.fnmatchcase` against the row's ``path``, both
  with ``\`` turned into ``/`` and both case-folded on a case-insensitive root, so ``*``
  crosses ``/``;
* ``all_rows`` keeps every row.

A diff change row whose root has no ``roots`` row raises
:class:`~sysdelta.domain.errors.StoreFormatError` when the stream reaches it.

Example:
    >>> _normalised("C:\\data\\A", case_insensitive=True)
    'c:/data/a'
"""

from __future__ import annotations

import fnmatch
import sqlite3
from itertools import product
from typing import TYPE_CHECKING, Final, cast

from ...application.models import SNAPSHOT_COLUMNS
from ...domain.classify import summarise
from ...domain.enums import DiffCategory, HashState, StoreKind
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
from .connection import fetched_rows, open_reader, read_identity, store_error
from .diff import DIFF_APPLICATION_ID
from .registry_cells import registry_cells
from .snapshot import SNAPSHOT_APPLICATION_ID, open_snapshot

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator, Mapping
    from pathlib import Path

    from ...application.models import RowQuery, StoredRoot
    from ...application.ports import StoreView
    from ...domain.enums import IncludeGroup
    from ...domain.records import FileRecord, RootInfo
    from ...domain.registry_changes import RegistryRow
    from .snapshot import SnapshotReader

_SELECT_CHANGES: Final = (
    "SELECT changes.root, changes.path, changes.rel_path, changes.old_rel_path, changes.category, "
    "changes.noise, changes.volatile, changes.changed, "
    "changes.old_kind, changes.new_kind, changes.old_size, changes.new_size, "
    "changes.old_mtime_ns, changes.new_mtime_ns, changes.old_hash, changes.new_hash, "
    "changes.value_name, changes.old_type, changes.new_type, changes.old_data, changes.new_data, "
    "roots.label AS root_label, roots.case_insensitive AS root_case_insensitive "
    "FROM changes LEFT JOIN roots ON roots.label = changes.root "
    "ORDER BY changes.change_id"
)

_Row = dict[str, object]
_TallyKey = tuple[DiffCategory, bool, bool]


def _normalised(path: str, *, case_insensitive: bool) -> str:
    """*path* (or a glob) as it is matched: ``\\`` as ``/``, case-folded on a case-insensitive root."""
    text = path.replace("\\", "/")
    return text.casefold() if case_insensitive else text


class _PathMatcher:
    """``query.path_glob`` prepared once for each case setting a root can have."""

    def __init__(self, glob: str | None) -> None:
        self._glob = glob
        self._folded = None if glob is None else _normalised(glob, case_insensitive=True)
        self._exact = None if glob is None else _normalised(glob, case_insensitive=False)

    def matches(self, path: str, *, case_insensitive: bool) -> bool:
        glob = self._folded if case_insensitive else self._exact
        if glob is None:
            return True
        return fnmatch.fnmatchcase(_normalised(path, case_insensitive=case_insensitive), glob)


def _visible_keys(include: frozenset[IncludeGroup]) -> frozenset[_TallyKey]:
    """Every ``(category, noise, volatile)`` that ``summarise`` counts as visible under *include*.

    Asking ``summarise`` itself, once per key, keeps one definition of visibility.
    """
    keys = product(DiffCategory, (False, True), (False, True))
    return frozenset(key for key in keys if summarise({key: 1}, include=include)[0][key[0]] == 1)


def _snapshot_row(info: RootInfo, record: FileRecord) -> _Row:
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


def _registry_row(info: RootInfo, stored: RegistryRow) -> _Row:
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


def _root_rows(reader: SnapshotReader, root: StoredRoot) -> Generator[_Row]:
    """The rows of one root in the store's order; closing it closes the reader's row generators too."""
    info = root.info
    if info.source_kind.is_registry:
        for stored in reader.registry_rows(root.root_id):
            yield _whole(_registry_row(info, stored))
    else:
        for _key, record in reader.root_files(root.root_id):
            yield _whole(_snapshot_row(info, record))


def _whole(cells: _Row) -> _Row:
    """*cells* as a row with every one of ``SNAPSHOT_COLUMNS``, in that order."""
    return {column: cells.get(column) for column in SNAPSHOT_COLUMNS}


class _SnapshotView:
    """Rows of a snapshot store, ordered by root label, then ``match_key``."""

    def __init__(self, reader: SnapshotReader) -> None:
        self._reader = reader
        self._roots = sorted(reader.roots(), key=lambda root: root.info.label)
        self._streams: list[Generator[_Row]] = []

    @property
    def kind(self) -> StoreKind:
        return StoreKind.SNAPSHOT

    def rows(self, query: RowQuery) -> Iterator[Mapping[str, object]]:
        stream = self._stream(query)
        self._streams.append(stream)
        return stream

    def _stream(self, query: RowQuery) -> Generator[_Row]:
        matcher = _PathMatcher(None if query.all_rows else query.path_glob)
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


class _DiffFilter:
    """``query`` prepared once: the visible tally keys, the categories and the path matcher."""

    def __init__(self, query: RowQuery) -> None:
        self._all = query.all_rows
        self._visible = _visible_keys(query.include)
        self._categories = query.categories
        self._matcher = _PathMatcher(query.path_glob)

    def keeps(self, row: _Row, category: DiffCategory, *, case_insensitive: bool) -> bool:
        if self._all:
            return True
        if (category, row["noise"] == 1, row["volatile"] == 1) not in self._visible:
            return False
        if self._categories and category not in self._categories:
            return False
        return self._matcher.matches(cast("str", row["path"]), case_insensitive=case_insensitive)


class _DiffView:
    """Rows of a diff store, ordered by ``change_id``."""

    def __init__(self, connection: sqlite3.Connection, path: Path) -> None:
        self._connection = connection
        self._path = path
        self._streams: list[Generator[_Row]] = []

    @property
    def kind(self) -> StoreKind:
        return StoreKind.DIFF

    def rows(self, query: RowQuery) -> Iterator[Mapping[str, object]]:
        stream = self._stream(query)
        self._streams.append(stream)
        return stream

    def _decode(self, stored: sqlite3.Row) -> tuple[_Row, DiffCategory]:
        """Check every column of one change row; ``StoreFormatError`` names the first bad one."""
        path = self._path
        category = category_cell(stored["category"], path)
        row: _Row = {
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
            "old_type": optional_text_cell(stored["old_type"], "old_type", path),
            "new_type": optional_text_cell(stored["new_type"], "new_type", path),
            "old_data": optional_text_cell(stored["old_data"], "old_data", path),
            "new_data": optional_text_cell(stored["new_data"], "new_data", path),
        }
        return row, category

    def _stream(self, query: RowQuery) -> Generator[_Row]:
        keep = _DiffFilter(query)
        try:
            cursor = self._connection.execute(_SELECT_CHANGES)
        except sqlite3.Error as exc:
            raise store_error(exc, self._path) from exc
        try:
            for stored in fetched_rows(cursor, self._path):
                row, category = self._decode(stored)
                require_root(stored, self._path)
                if keep.keeps(row, category, case_insensitive=bool(stored["root_case_insensitive"])):
                    yield row
        finally:
            cursor.close()

    def close(self) -> None:
        for stream in self._streams:
            stream.close()
        self._streams.clear()
        self._connection.close()


def _open_diff(connection: sqlite3.Connection, path: Path, user_version: int) -> StoreView:
    try:
        check_diff_version(user_version, path)
    except BaseException:
        connection.close()
        raise
    connection.row_factory = sqlite3.Row
    return _DiffView(connection, path)


def open_store(path: Path) -> StoreView:
    """Open the store file at the absolute *path* read-only, as a snapshot or a diff view.

    Args:
        path: Absolute path of a ``.sdsnap`` or ``.sddiff`` file; the name does not matter.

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
    connection.close()
    if application_id != SNAPSHOT_APPLICATION_ID:
        raise StoreFormatError(f"{path}: not a sysdelta store (neither a snapshot nor a diff)")
    reader = open_snapshot(path)
    try:
        return _SnapshotView(reader)
    except BaseException:
        reader.close()
        raise


__all__ = ["open_store"]
