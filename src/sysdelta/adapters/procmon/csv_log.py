r"""The reader of Process Monitor's logs saved as CSV.

A CSV holds less than a PML: no computer name, and by default no user, no program path and only the time of day. What
an event did stands in the text of its details. The file may come from anywhere, so the length of a row and the number
of processes are bounded; the reader holds one row and a number per process.
"""

from __future__ import annotations

import csv
import re
from hashlib import blake2b
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from ...domain.procmon import (
    EventDetail,
    LogEvent,
    LogProcess,
    ProcessSeen,
    concerns_no_change,
    control_name,
    is_advanced_output,
)
from .log_file import LogFile

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence
    from pathlib import Path

    from ...application.ports import LogSource
    from ...domain.errors import LogFormatError

#: Two paths and a command line, each of 32,767 characters, need less than half of it. It bounds the row, not only a
#: line: a quote that is never closed joins any number of lines to one row.
_MAX_ROW_SIZE: Final = 1024 * 1024
#: Far above what one recording holds; the reader holds a number per process.
_MAX_PROCESSES: Final = 100_000

_REQUIRED: Final = ("Process Name", "Operation", "Path", "Result", "Detail")
#: The first one the log has gives the time of an event.
_TIMES: Final = ("Date & Time", "Time of Day")

_ADVANCED: Final = "saved with Advanced Output; switch it off in Process Monitor (Filter menu) and save again"

_PID_RE: Final = re.compile(r"[0-9]{1,10}")
#: A control Process Monitor has no name for: ``0x98344 (Device:0x9 Function:209 Method: 0)``.
_CONTROL_RE: Final = re.compile(r"0x([0-9A-Fa-f]{1,8})(?: .*)?", re.DOTALL)

_SEPARATOR: Final = ", "
_COLON: Final = ": "


def _rest(text: str, key: str) -> str | None:
    """Return everything behind *key* in the details *text*, None without the key.

    Example:
        >>> _rest("ReplaceIfExists: False, FileName: C:\\\\a, b.txt", "FileName")
        'C:\\\\a, b.txt'
    """
    start = f"{key}{_COLON}"
    if text.startswith(start):
        return text[len(start) :]
    _, found, rest = text.partition(f"{_SEPARATOR}{start}")
    return rest if found else None


def _value(text: str, key: str) -> str | None:
    """Return the value of *key* in the details *text*, for a value that holds no comma."""
    rest = _rest(text, key)
    return None if rest is None else rest.partition(_SEPARATOR)[0]


def _flags(text: str, key: str) -> tuple[str, ...] | None:
    """Return the list of *key* in the details *text*, which ends where the next key begins.

    Example:
        >>> _flags("Options: Directory, Delete On Close, Attributes: N", "Options")
        ('Directory', 'Delete On Close')
    """
    rest = _rest(text, key)
    if rest is None:
        return None
    before_next_key = rest.partition(_COLON)
    flags = before_next_key[0].split(_SEPARATOR)
    # What stands before a colon is the next key, not a flag.
    return tuple(flags[:-1] if before_next_key[1] else flags)


def _create_file(text: str) -> EventDetail:
    options = _flags(text, "Options") or ()
    return EventDetail(open_result=_value(text, "OpenResult"), delete_on_close="Delete On Close" in options)


def _read_or_write(text: str) -> EventDetail:
    # "Paging I/O" and "Synchronous Paging I/O".
    return EventDetail(paging=any(flag.endswith("Paging I/O") for flag in _flags(text, "I/O Flags") or ()))


def _create_mapping(text: str) -> EventDetail:
    return EventDetail(page_protection=_value(text, "PageProtection"))


def _control(text: str) -> EventDetail:
    control = _value(text, "Control")
    code = _CONTROL_RE.fullmatch(control or "")
    return EventDetail(control=control_name(int(code[1], 16)) if code else control)


def _new_name(text: str) -> EventDetail:
    return EventDetail(new_path=_rest(text, "FileName"))


def _new_key_name(text: str) -> EventDetail:
    return EventDetail(new_path=_rest(text, "New Name"))


def _disposition(text: str) -> EventDetail:
    delete = _value(text, "Delete")
    return EventDetail(delete=None if delete is None else delete == "True")


def _disposition_flags(text: str) -> EventDetail:
    flags = _flags(text, "Flags")
    return EventDetail(delete=None if flags is None else "FILE_DISPOSITION_DELETE" in flags)


def _create_key(text: str) -> EventDetail:
    return EventDetail(key_created=_value(text, "Disposition") == "REG_CREATED_NEW_KEY")


#: How to read the details of the operations that say more than their path. The details of the others are not read:
#: they can hold names of files, which may look like any key.
_DETAILS: Final[Mapping[str, Callable[[str], EventDetail]]] = MappingProxyType(
    {
        "CreateFile": _create_file,
        "ReadFile": _read_or_write,
        "WriteFile": _read_or_write,
        "CreateFileMapping": _create_mapping,
        "FileSystemControl": _control,
        "SetRenameInformationFile": _new_name,
        "SetRenameInformationEx": _new_name,
        "SetRenameInformationExBypassAccessCheck": _new_name,
        "SetLinkInformationFile": _new_name,
        "SetDispositionInformationFile": _disposition,
        "SetDispositionInformationEx": _disposition_flags,
        "RegCreateKey": _create_key,
        "RegRenameKey": _new_key_name,
    }
)
_NO_DETAIL: Final = EventDetail()


def _detail(operation: str, text: str) -> EventDetail:
    decode = _DETAILS.get(operation)
    return _NO_DETAIL if decode is None else decode(text)


class _Rows:
    """The rows of a CSV file from its beginning, each one bounded in length.

    Raises:
        LogFormatError: From ``read``: the row is damaged; the message names the line it begins in.
        StoreAccessError: From ``read``: the file cannot be read.
    """

    def __init__(self, file: LogFile) -> None:
        self._file = file
        self._at = 0
        self._lines_read = 0
        self._row_line = 1
        self._row_size = 0
        self._reader = csv.reader(self._lines(), strict=True)

    def read(self) -> list[str] | None:
        """Return the next row, None behind the last one."""
        self._row_line = self._lines_read + 1
        self._row_size = 0
        try:
            return next(self._reader, None)
        except csv.Error as exc:
            raise self.refusal(f"not valid CSV ({exc})") from exc

    def refusal(self, reason: str) -> LogFormatError:
        """Return the error that says what is wrong with the row read last."""
        return self._file.refusal(f"line {self._row_line}: {reason}; the log is damaged or cut off: save it again")

    def _lines(self) -> Iterator[str]:
        while line := self._next_line():
            # Only the first line can begin with a byte order mark.
            encoding = "utf-8" if self._lines_read else "utf-8-sig"
            self._lines_read += 1
            try:
                text = line.decode(encoding)
            except UnicodeDecodeError as exc:
                raise self.refusal("not UTF-8 text") from exc
            yield text

    def _next_line(self) -> bytes:
        left = _MAX_ROW_SIZE - self._row_size
        line = self._file.read_line(self._at, left + 1)
        if len(line) > left:
            raise self.refusal("longer than 1 MiB")
        self._at += len(line)
        self._row_size += len(line)
        return line


class _Columns:
    """Where the columns of a log stand.

    Raises:
        LogFormatError: When it is made: a column that is needed is missing.
    """

    def __init__(self, file: LogFile, header: Sequence[str]) -> None:
        self._places = {name: place for place, name in enumerate(header)}
        self.count = len(header)
        missing = [name for name in _REQUIRED if name not in self._places]
        if missing:
            advice = "save the log with the default columns, in English"
            raise file.refusal(f"no Process Monitor log, or without the columns {', '.join(missing)}: {advice}")
        self.time = next((name for name in _TIMES if name in self._places), "")

    def text(self, row: Sequence[str], name: str) -> str:
        """Return the text of *row* in the column *name*, empty when the log does not have it."""
        place = self._places.get(name)
        return "" if place is None else row[place]


class _Processes:
    """Gives each process of a log its number; holds a digest of each one, not its texts."""

    def __init__(self) -> None:
        self._numbers: dict[bytes, int] = {}

    def number(self, process: LogProcess) -> tuple[int, bool]:
        """Return the number of *process* and whether it is new.

        Raises:
            OverflowError: The log has more processes than are held.
        """
        identity = (process.name, process.pid, process.user, process.image_path, process.command_line)
        # repr keeps neighbouring texts apart whatever characters they hold.
        key = blake2b(repr(identity).encode(), digest_size=16).digest()
        number = self._numbers.get(key)
        if number is not None:
            return number, False
        if len(self._numbers) == _MAX_PROCESSES:
            raise OverflowError
        self._numbers[key] = len(self._numbers)
        return self._numbers[key], True


def _process(columns: _Columns, row: Sequence[str]) -> LogProcess:
    pid = columns.text(row, "PID")
    return LogProcess(
        name=columns.text(row, "Process Name"),
        pid=int(pid) if _PID_RE.fullmatch(pid) else None,
        image_path=columns.text(row, "Image Path"),
        user=columns.text(row, "User"),
        command_line=columns.text(row, "Command Line"),
    )


class _CsvLog:
    """A CSV log as a :class:`~sysdelta.application.ports.LogSource`.

    Raises:
        LogFormatError: When it is made: the file is no such log.
        StoreAccessError: When it is made: the file cannot be read.
    """

    #: A CSV does not name the computer, and its times are text in the format of the user.
    host: str | None = None
    first_time_ns: int | None = None
    #: A damaged row ends the run: where the next one begins cannot be told.
    damaged: int = 0

    def __init__(self, file: LogFile) -> None:
        self._file = file
        self._read = 0
        self._start()

    @property
    def read(self) -> int:
        return self._read

    def close(self) -> None:
        self._file.close()

    def items(self) -> Iterator[ProcessSeen | LogEvent]:
        """Yield the file and registry events in order, each process before its first one.

        Raises:
            LogFormatError: A row is damaged, the log was saved with Advanced Output or has too many processes.
            StoreAccessError: The file cannot be read to the end.
        """
        self._read = 0
        processes = _Processes()
        rows, columns = self._start()
        while (row := rows.read()) is not None:
            if len(row) != columns.count:
                raise rows.refusal(f"{len(row)} fields instead of {columns.count}")
            self._read += 1
            operation = columns.text(row, "Operation")
            if is_advanced_output(operation):
                raise self._file.refusal(_ADVANCED)
            if not concerns_no_change(operation):
                yield from self._event(columns, row, processes)

    def _start(self) -> tuple[_Rows, _Columns]:
        rows = _Rows(self._file)
        return rows, _Columns(self._file, rows.read() or ())

    def _event(self, columns: _Columns, row: Sequence[str], processes: _Processes) -> Iterator[ProcessSeen | LogEvent]:
        process = _process(columns, row)
        try:
            number, is_new = processes.number(process)
        except OverflowError:
            reason = f"more than {_MAX_PROCESSES:,} processes: split the recording or save it as PML"
            raise self._file.refusal(reason) from None
        if is_new:
            yield ProcessSeen(number, process)
        operation = columns.text(row, "Operation")
        yield LogEvent(
            process=number,
            operation=operation,
            path=columns.text(row, "Path"),
            result=columns.text(row, "Result"),
            detail=_detail(operation, columns.text(row, "Detail")),
            time=columns.text(row, columns.time),
            time_ns=None,
        )


def open_csv(path: Path) -> LogSource:
    """Open a log saved as CSV.

    Args:
        path: The file.

    Returns:
        The log; the caller closes it.

    Raises:
        LogFormatError: The file is no such log, or lacks a column that is needed.
        StoreAccessError: The file cannot be read, or is not a regular file.
    """
    file = LogFile(path)
    try:
        return _CsvLog(file)
    except BaseException:
        file.close()
        raise


__all__ = ["open_csv"]
