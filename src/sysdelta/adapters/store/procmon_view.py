"""Read a ``.sdproc`` file as rows of ``PROCMON_COLUMNS``: one row per change and cause.

A change without a cause is one row whose columns from ``process`` on are None. The rows come in the order of
``change_id`` and ``cause_id``, one at a time from a cursor that sorts nothing.

A row whose partner in another table is gone is refused with
:class:`~sysdelta.domain.errors.StoreFormatError`: left out, or shown as a change nobody made, it would be a
wrong answer. Causes that belong to no change are noticed when the last row was read.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from functools import partial
from typing import TYPE_CHECKING, Final, cast

from ...application.models import PROCMON_COLUMNS
from ...domain.enums import ChangeEffect, Explained, StoreKind
from ...domain.errors import StoreFormatError
from .change_cells import (
    category_cell,
    enum_cell,
    flag_cell,
    int_cell,
    optional_int_cell,
    optional_text_cell,
    require_root,
    text_cell,
)
from .change_rows import ChangeFilter, ChangeView, selected_rows
from .connection import schema_error
from .procmon import PROCMON_SCHEMA_VERSION

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from ...application.models import RowQuery
    from ...application.ports import StoreView
    from ...domain.enums import DiffCategory
    from .change_rows import Row

SELECT_CAUSES: Final = (
    "SELECT changes.root, changes.path, changes.value_name, changes.category, changes.noise, changes.volatile, "
    "changes.explained, processes.name AS process, processes.pid, processes.image_path, processes.user, "
    "processes.command_line, causes.operation, causes.effect, causes.events, causes.first_time, causes.last_time, "
    "causes.earlier, causes.via, causes.cause_id, causes.process_id, processes.process_id AS known_process_id, "
    "roots.label AS root_label, roots.case_insensitive AS root_case_insensitive "
    "FROM changes LEFT JOIN roots ON roots.label = changes.root "
    "LEFT JOIN causes ON causes.change_id = changes.change_id "
    "LEFT JOIN processes ON processes.process_id = causes.process_id "
    "ORDER BY changes.change_id, causes.cause_id"
)
_COUNT_CAUSES: Final = "SELECT COUNT(*) AS causes FROM causes"


class _ResultFilter:
    """``query`` prepared once: what a list of changes is filtered by, the program and the verdict."""

    def __init__(self, query: RowQuery) -> None:
        self._all = query.all_rows
        self._change = ChangeFilter(query)
        self._process = None if query.process is None else query.process.casefold()
        self._unexplained = query.unexplained

    def keeps(self, row: Row, category: DiffCategory, *, case_insensitive: bool) -> bool:
        """Tell whether the query keeps *row*, a change of *category* in a root with this case setting."""
        if self._all:
            return True
        if self._unexplained and row["explained"] != Explained.NO:
            return False
        if self._process is not None and not self._is_by_program(row["process"]):
            return False
        return self._change.keeps(row, category, case_insensitive=case_insensitive)

    def _is_by_program(self, name: object) -> bool:
        return isinstance(name, str) and name.casefold() == self._process


def _change_cells(stored: sqlite3.Row, category: DiffCategory, path: Path) -> Row:
    """The checked columns of the change itself."""
    return {
        "root": text_cell(stored["root"], "root", path),
        "path": text_cell(stored["path"], "path", path),
        "value_name": optional_text_cell(stored["value_name"], "value_name", path),
        "category": category.value,
        "noise": flag_cell(stored["noise"], "noise", path),
        "volatile": flag_cell(stored["volatile"], "volatile", path),
        "explained": enum_cell(Explained, stored["explained"], "explained", path).value,
    }


def _cause_cells(stored: sqlite3.Row, path: Path) -> Row:
    """The checked columns of the cause and its program."""
    if stored["known_process_id"] is None:
        raise StoreFormatError(f"{path}: invalid change row: process {stored['process_id']!r} has no processes row")
    return {
        "process": text_cell(stored["process"], "process", path),
        "pid": optional_int_cell(stored["pid"], "pid", path),
        "image_path": text_cell(stored["image_path"], "image_path", path),
        "user": text_cell(stored["user"], "user", path),
        "command_line": text_cell(stored["command_line"], "command_line", path),
        "operation": text_cell(stored["operation"], "operation", path),
        "effect": enum_cell(ChangeEffect, stored["effect"], "effect", path).value,
        "events": int_cell(stored["events"], "events", path),
        "first_time": text_cell(stored["first_time"], "first_time", path),
        "last_time": text_cell(stored["last_time"], "last_time", path),
        "earlier": flag_cell(stored["earlier"], "earlier", path),
        "via": optional_text_cell(stored["via"], "via", path),
    }


def _decode(stored: sqlite3.Row, path: Path) -> tuple[Row, DiffCategory]:
    """Check every column of one row; ``StoreFormatError`` names the first bad one."""
    category = category_cell(stored["category"], path)
    cells = _change_cells(stored, category, path)
    if stored["cause_id"] is not None:
        cells |= _cause_cells(stored, path)
    elif cells["explained"] != Explained.NO:
        raise StoreFormatError(
            f"{path}: invalid change row: explained is {cells['explained']!r} but no cause is listed"
        )
    return {column: cells.get(column) for column in PROCMON_COLUMNS}, category


def _refuse_lost_causes(connection: sqlite3.Connection, path: Path, *, seen: int) -> None:
    """Refuse a result that holds more causes than the *seen* ones its changes led to."""
    with closing(selected_rows(connection, _COUNT_CAUSES, path)) as counted:
        # COUNT(*) is one row holding one integer, whatever the file holds.
        lost = cast("int", next(counted)["causes"]) - seen
    if lost:
        raise StoreFormatError(f"{path}: invalid change row: {lost} of the causes belong to no change")


def _result_rows(connection: sqlite3.Connection, path: Path, query: RowQuery) -> Generator[Row]:
    """The rows of the open result *path* that *query* keeps."""
    keep = _ResultFilter(query)
    causes = 0
    with closing(selected_rows(connection, SELECT_CAUSES, path)) as changes:
        for stored in changes:
            row, category = _decode(stored, path)
            require_root(stored, path)
            folded = flag_cell(stored["root_case_insensitive"], "case_insensitive", path)
            causes += stored["cause_id"] is not None
            if keep.keeps(row, category, case_insensitive=folded == 1):
                yield row
    _refuse_lost_causes(connection, path, seen=causes)


def open_result(connection: sqlite3.Connection, path: Path, user_version: int) -> StoreView:
    """Return the view of the result file *path*, already open as *connection*.

    Args:
        connection: The open connection; the view closes it, and so does a refusal.
        path: The file, for messages.
        user_version: Its schema version.

    Raises:
        SchemaVersionError: This release does not read that version.
    """
    if user_version != PROCMON_SCHEMA_VERSION:
        connection.close()
        raise schema_error(
            path,
            kind="procmon result",
            found=user_version,
            supported=PROCMON_SCHEMA_VERSION,
            redo="run sysdelta procmon again",
        )
    connection.row_factory = sqlite3.Row
    return ChangeView(StoreKind.PROCMON, connection, partial(_result_rows, connection, path))


__all__ = ["SELECT_CAUSES", "open_result"]
