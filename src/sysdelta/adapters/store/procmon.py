"""The ``.sdproc`` store: which programs made each change of a diff, by the Process Monitor logs.

The result is written to a private partial file (see
:func:`~sysdelta.adapters.store.connection.create_partial`) and renamed onto the output when it is complete,
so a run that fails leaves nothing. Both that file and the working file of the
:class:`~sysdelta.adapters.store.trace.TraceStore` hold command lines or paths of every user, so only this
user, the administrators and the system may read them.

A process goes into the result when it is first seen, because the log names it before its events and memory must
not hold every command line. Those that caused nothing are deleted before the file is finished, with
``secure_delete`` on, which overwrites them: a command line can hold a password.

Example:
    >>> PROCMON_APPLICATION_ID.to_bytes(4, "big")
    b'SDP1'
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from .connection import (
    bindable,
    create_partial,
    create_store,
    discard_partial,
    other_partials,
    prepare_output,
    refuse_output_among,
    store_error,
    write_via_partial,
)
from .trace import TraceStore

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Iterator
    from pathlib import Path

    from ...application.models import Act, ProcmonHead, ProcmonRequest, ProcmonResult
    from ...application.ports import ProcmonSink
    from ...domain.enums import Explained
    from ...domain.procmon import LogProcess
    from ...domain.procmon_paths import ChangeRow

#: ``PRAGMA application_id`` of a result store: ASCII ``SDP1``.
PROCMON_APPLICATION_ID: Final = 0x53445031
#: ``PRAGMA user_version`` of the schema this release writes.
PROCMON_SCHEMA_VERSION: Final = 1

_FORMAT_NAME: Final = "sdproc"

_SCHEMA: Final = f"""
PRAGMA application_id = {PROCMON_APPLICATION_ID};
PRAGMA user_version = {PROCMON_SCHEMA_VERSION};
PRAGMA secure_delete = ON;

CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE roots (label TEXT PRIMARY KEY, case_insensitive INTEGER NOT NULL) WITHOUT ROWID;
CREATE TABLE processes (
    process_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    pid INTEGER,
    parent_pid INTEGER,
    image_path TEXT NOT NULL,
    user TEXT NOT NULL,
    command_line TEXT NOT NULL,
    started TEXT NOT NULL
);
CREATE TABLE changes (
    change_id INTEGER PRIMARY KEY,
    root TEXT NOT NULL REFERENCES roots(label),
    path TEXT NOT NULL,
    value_name TEXT,
    category TEXT NOT NULL,
    noise INTEGER NOT NULL,
    volatile INTEGER NOT NULL,
    explained TEXT NOT NULL
);
CREATE TABLE causes (
    cause_id INTEGER PRIMARY KEY,
    change_id INTEGER NOT NULL REFERENCES changes(change_id),
    process_id INTEGER NOT NULL REFERENCES processes(process_id),
    operation TEXT NOT NULL,
    effect TEXT NOT NULL,
    events INTEGER NOT NULL,
    first_time TEXT NOT NULL,
    last_time TEXT NOT NULL,
    earlier INTEGER NOT NULL,
    via TEXT
);
CREATE INDEX causes_change ON causes (change_id);
CREATE INDEX causes_process ON causes (process_id);
"""

_ADD_PROCESS: Final = "INSERT INTO processes VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
_ADD_CHANGE: Final = "INSERT INTO changes VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
_ADD_CAUSE: Final = "INSERT INTO causes VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
_DROP_IDLE_PROCESSES: Final = """
DELETE FROM processes WHERE NOT EXISTS (SELECT 1 FROM causes WHERE causes.process_id = processes.process_id)
"""


def _json_text(value: object) -> str:
    """JSON as stored in a column: sorted keys, ASCII only."""
    return json.dumps(value, sort_keys=True, ensure_ascii=True)


def _meta_rows(request: ProcmonRequest, head: ProcmonHead) -> Iterator[tuple[str, str]]:
    """The ``meta`` rows; ``user_sid`` is missing when the user is not known."""
    yield "format", _FORMAT_NAME
    yield "schema_version", str(PROCMON_SCHEMA_VERSION)
    yield "tool_version", request.tool_version
    yield "created_utc", datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    yield "diff", str(request.diff)
    yield "logs", _json_text([str(log) for log in request.logs])
    if head.user_sid is not None:
        yield "user_sid", head.user_sid
    yield "events", _json_text(asdict(head.events))
    yield "notices", _json_text([{"code": notice.code.value, "message": notice.message} for notice in head.notices])


class _ResultSink:
    """The :class:`~sysdelta.application.ports.ProcmonSink` that writes the tables of an open store."""

    def __init__(self, connection: sqlite3.Connection, request: ProcmonRequest, partial: Path) -> None:
        self._connection = connection
        self._request = request
        self._partial = partial

    def _run(self, sql: str, values: Iterable[object] = ()) -> None:
        try:
            self._connection.execute(sql, tuple(bindable(value) for value in values))
        except sqlite3.Error as exc:
            raise store_error(exc, self._partial) from exc

    def leftover_partials(self) -> Iterator[Path]:
        return other_partials(self._request.output, own=self._partial)

    def add_process(self, process_id: int, process: LogProcess) -> None:
        texts = (process.image_path, process.user, process.command_line, process.started)
        self._run(_ADD_PROCESS, (process_id, process.name, process.pid, process.parent_pid, *texts))

    def add_change(self, change: ChangeRow, explained: Explained) -> None:
        flags = (int(change.noise), int(change.volatile), explained.value)
        named = (change.change_id, change.root, change.path, change.value_name, change.category.value)
        self._run(_ADD_CHANGE, (*named, *flags))

    def add_cause(self, change_id: int, act: Act) -> None:
        done = (act.process_id, act.operation, act.effect.value, act.events, act.first_time, act.last_time)
        self._run(_ADD_CAUSE, (change_id, *done, int(act.earlier), act.via))

    def finish(self, head: ProcmonHead) -> None:
        self._run(_DROP_IDLE_PROCESSES)
        for root in head.roots:
            self._run("INSERT INTO roots VALUES (?, ?)", (root.label, int(root.case_insensitive)))
        for row in _meta_rows(self._request, head):
            self._run("INSERT INTO meta VALUES (?, ?)", row)
        try:
            self._connection.commit()
        except sqlite3.Error as exc:
            raise store_error(exc, self._partial) from exc


def write_procmon(request: ProcmonRequest, fill: Callable[[ProcmonSink], ProcmonResult]) -> ProcmonResult:
    """Write the result file of *request* with *fill*; it appears at the output when it is complete.

    Args:
        request: The run; its diff, logs and output are looked at before *fill* is called.
        fill: Hands every process, change and cause to the sink, calls its ``finish`` and returns the result.

    Returns:
        What *fill* returned.

    Raises:
        OutputExistsError: The output exists and ``request.force`` is not set.
        StoreAccessError: The output is the diff or one of the logs, or the file cannot be written.
    """
    refuse_output_among(request.output, (request.diff, *request.logs), message="the output path is one of the inputs")
    target = prepare_output(request.output, force=request.force)

    def write(partial: Path) -> ProcmonResult:
        connection = create_store(partial, _SCHEMA)
        try:
            return fill(_ResultSink(connection, request, partial))
        finally:
            connection.close()

    return write_via_partial(target, write, what="result")


@contextmanager
def open_trace(output: Path) -> Generator[TraceStore]:
    """Open an empty :class:`~sysdelta.application.ports.Trace` in a private file beside *output*.

    Args:
        output: Absolute path of the file the trace is needed for.

    Yields:
        The trace; its file is deleted when the block ends, however it ends.

    Raises:
        StoreAccessError: The file cannot be made.
    """
    partial = create_partial(output)
    try:
        with TraceStore(partial) as trace:
            yield trace
    finally:
        discard_partial(partial)


__all__ = ["PROCMON_APPLICATION_ID", "PROCMON_SCHEMA_VERSION", "open_trace", "write_procmon"]
