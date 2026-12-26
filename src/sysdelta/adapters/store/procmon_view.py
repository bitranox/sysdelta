"""Read a ``.sdproc`` file as rows of ``PROCMON_COLUMNS``: one row per change and cause.

A change without a cause is one row whose columns from ``process`` on are None. The rows come in the order of
``change_id`` and ``cause_id``, one at a time from a cursor that sorts nothing.

A row whose partner in another table is gone is refused with
:class:`~sysdelta.domain.errors.StoreFormatError`: left out, or shown as a change nobody made, it would be a
wrong answer. Causes that belong to no change are noticed when the last row was read.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from functools import partial
from typing import TYPE_CHECKING, Final, cast

from ...application.models import PROCMON_COLUMNS, CauseRow, Notice, ProgramTotals, ResultFacts
from ...domain.enums import ChangeEffect, Explained, NoticeCode, StoreKind
from ...domain.errors import StoreFormatError
from ...domain.procmon import PASSIVE_EFFECTS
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
from .change_rows import ChangeFilter, ChangeView, selected_rows, visible_keys
from .connection import schema_error
from .procmon import PROCMON_SCHEMA_VERSION

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator, Mapping
    from pathlib import Path

    from ...application.models import RowQuery
    from ...application.ports import ProcmonView
    from ...domain.enums import DiffCategory, IncludeGroup
    from .change_rows import Row

SELECT_CAUSES: Final = (
    "SELECT changes.change_id, changes.root, changes.path, changes.value_name, changes.category, changes.noise, "
    "changes.volatile, changes.explained, processes.name AS process, processes.pid, processes.image_path, "
    "processes.user, processes.command_line, causes.operation, causes.effect, causes.events, "
    "causes.first_time, causes.last_time, causes.earlier, causes.via, causes.cause_id, causes.process_id, "
    "processes.process_id AS known_process_id, roots.label AS root_label, "
    "roots.case_insensitive AS root_case_insensitive "
    "FROM changes LEFT JOIN roots ON roots.label = changes.root "
    "LEFT JOIN causes ON causes.change_id = changes.change_id "
    "LEFT JOIN processes ON processes.process_id = causes.process_id "
    "ORDER BY changes.change_id, causes.cause_id"
)
_COUNT_CAUSES: Final = "SELECT COUNT(*) AS causes FROM causes"
#: ``{keys}`` stands for one ``(?, ?, ?)`` per category, noise and volatile that is visible, ``{passive}`` for
#: one ``?`` per effect that changes nothing: a program that only read or failed made no change.
_SELECT_PROGRAMS: Final = (
    "SELECT causes.process_id, COUNT(DISTINCT causes.change_id) AS changes, SUM(causes.events) AS events, "
    "MAX(typeof(causes.events) <> 'integer') AS not_counted "
    "FROM causes JOIN changes ON changes.change_id = causes.change_id "
    "WHERE changes.explained <> 'no' AND (changes.category, changes.noise, changes.volatile) IN (VALUES {keys}) "
    "AND causes.effect NOT IN ({passive}) "
    "GROUP BY causes.process_id ORDER BY changes DESC, events DESC, causes.process_id"
)
_SELECT_META: Final = "SELECT value FROM meta WHERE key = ?"
_SELECT_PROGRAM: Final = "SELECT name, pid FROM processes WHERE process_id = ?"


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


def _result_causes(connection: sqlite3.Connection, path: Path, query: RowQuery) -> Generator[CauseRow]:
    """The rows of the open result *path* that *query* keeps, each with the numbers it goes by."""
    keep = _ResultFilter(query)
    causes = 0
    with closing(selected_rows(connection, SELECT_CAUSES, path)) as changes:
        for stored in changes:
            row, category = _decode(stored, path)
            require_root(stored, path)
            folded = flag_cell(stored["root_case_insensitive"], "case_insensitive", path)
            causes += stored["cause_id"] is not None
            if keep.keeps(row, category, case_insensitive=folded == 1):
                # change_id is the table's rowid and process_id was found in one, so both are integers.
                yield CauseRow(change_id=stored["change_id"], process_id=stored["known_process_id"], row=row)
    _refuse_lost_causes(connection, path, seen=causes)


def _result_rows(connection: sqlite3.Connection, path: Path, query: RowQuery) -> Generator[Mapping[str, object]]:
    with closing(_result_causes(connection, path, query)) as causes:
        for cause in causes:
            yield cause.row


def _program_totals(
    connection: sqlite3.Connection, path: Path, include: frozenset[IncludeGroup]
) -> Generator[ProgramTotals]:
    """What each program did to the changes visible under *include*, the busiest first.

    SQLite may sort in a file of the temp folder, so the sorted rows hold numbers only; a name is read after.
    """
    visible = sorted(visible_keys(include))
    passive = sorted(PASSIVE_EFFECTS)
    sql = _SELECT_PROGRAMS.format(keys=", ".join(["(?, ?, ?)"] * len(visible)), passive=", ".join(["?"] * len(passive)))
    parameters = [cell for category, noise, volatile in visible for cell in (category.value, noise, volatile)]
    parameters += [effect.value for effect in passive]
    with closing(selected_rows(connection, sql, path, parameters)) as programs:
        for stored in programs:
            if stored["not_counted"]:
                raise StoreFormatError(f"{path}: invalid change row: events is not an integer")
            name, pid = _program(connection, path, stored["process_id"])
            yield ProgramTotals(name=name, pid=pid, changes=stored["changes"], events=stored["events"])


def _program(connection: sqlite3.Connection, path: Path, number: int) -> tuple[str, int | None]:
    """The name and the process id of program *number*."""
    with closing(selected_rows(connection, _SELECT_PROGRAM, path, (number,))) as found:
        program = next(found, None)
    if program is None:
        raise StoreFormatError(f"{path}: invalid change row: process {number!r} has no processes row")
    return text_cell(program["name"], "name", path), optional_int_cell(program["pid"], "pid", path)


def _meta_text(connection: sqlite3.Connection, path: Path, key: str) -> str | None:
    """The ``meta`` text *key*, or None when the result has none."""
    with closing(selected_rows(connection, _SELECT_META, path, (key,))) as found:
        stored = next(found, None)
    if stored is None:
        return None
    if not isinstance(stored["value"], str):
        raise _bad_meta(path, key)
    return stored["value"]


def _bad_meta(path: Path, key: str) -> StoreFormatError:
    return StoreFormatError(f"{path}: invalid result metadata: {key} is not readable")


def _notice(stored: object) -> Notice:
    """One stored warning; ``ValueError`` when it is none."""
    fields = cast("dict[str, object]", stored) if isinstance(stored, dict) else {}
    message = fields.get("message")
    if not isinstance(message, str):
        raise ValueError("no message")
    return Notice(code=NoticeCode(fields.get("code")), message=message)


def _notices(connection: sqlite3.Connection, path: Path) -> tuple[Notice, ...]:
    """The warnings of the run. A result that lost them is refused: silence would read as "no limits"."""
    text = _meta_text(connection, path, "notices")
    try:
        stored: object = None if text is None else json.loads(text)
        if not isinstance(stored, list):
            raise ValueError("no list")
        return tuple(_notice(item) for item in cast("list[object]", stored))
    except (ValueError, RecursionError) as exc:
        raise _bad_meta(path, "notices") from exc


class _ResultView(ChangeView):
    """The :class:`~sysdelta.application.ports.ProcmonView` of an open result file."""

    def __init__(self, connection: sqlite3.Connection, path: Path) -> None:
        super().__init__(StoreKind.PROCMON, connection, partial(_result_rows, connection, path))
        self._path = path

    def result_facts(self) -> ResultFacts:
        user_sid = _meta_text(self._connection, self._path, "user_sid")
        return ResultFacts(user_sid=user_sid, notices=_notices(self._connection, self._path))

    def causes(self, query: RowQuery) -> Iterator[CauseRow]:
        stream = _result_causes(self._connection, self._path, query)
        self.end_on_close(stream)
        return stream

    def programs(self, include: frozenset[IncludeGroup]) -> Iterator[ProgramTotals]:
        stream = _program_totals(self._connection, self._path, include)
        self.end_on_close(stream)
        return stream


def open_result(connection: sqlite3.Connection, path: Path, user_version: int) -> ProcmonView:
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
    return _ResultView(connection, path)


__all__ = ["SELECT_CAUSES", "open_result"]
