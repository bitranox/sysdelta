"""Reads a PML log, Process Monitor's own format, one event at a time.

The file is untrusted. Each offset, size and count from it is checked against the size of the file and a fixed limit
before it is used, so a damaged log is refused or its damaged events are counted; it cannot make the reader hold more
than a few buffers and one number per process.
"""

from __future__ import annotations

import os
import stat
from typing import TYPE_CHECKING, BinaryIO, Final

from ...domain.errors import LogFormatError, StoreAccessError
from ...domain.procmon import LogProcess, ProcessSeen
from ...domain.registry import filetime_ns
from .pml_layout import (
    COUNT,
    EVENT,
    EVENT_OFFSET,
    EXTRA_SIZE,
    HEADER_SIZE,
    MAX_READ_DETAILS,
    PROCESS,
    DamageError,
    ProcessNumbers,
    check_inside,
    check_processes,
    check_string_size,
    check_strings,
    concerns_changes,
    parse_event,
    parse_event_head,
    parse_header,
    string_text,
    time_text,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path
    from struct import Struct

    from ...application.ports import LogSource
    from ...domain.procmon import LogEvent
    from .pml_layout import EventHead

#: As much of a list of offsets as is read and held at a time.
_CHUNK_SIZE: Final = 64 * 1024


class _LogFile:
    """A file read at given offsets; every failure names it.

    Raises:
        StoreAccessError: From every method but ``close``: the file cannot be read.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            # Asked before it is opened: opening a named pipe waits for a writer.
            if not stat.S_ISREG(path.stat().st_mode):
                msg = f"{path}: the log is not a regular file"
                raise StoreAccessError(msg)
            self._handle: BinaryIO = path.open("rb")
        except OSError as exc:
            raise self._unreadable(exc) from exc
        try:
            self.size = os.fstat(self._handle.fileno()).st_size
        except OSError as exc:
            self.close()
            raise self._unreadable(exc) from exc

    def _unreadable(self, exc: OSError) -> StoreAccessError:
        return StoreAccessError(f"{self.path}: cannot read the log: {exc}")

    def refusal(self, reason: object) -> LogFormatError:
        return LogFormatError(f"{self.path}: {reason}")

    def read_up_to(self, at: int, length: int) -> bytes:
        try:
            self._handle.seek(at)
            return self._handle.read(length)
        except OSError as exc:
            raise self._unreadable(exc) from exc

    def read(self, at: int, length: int) -> bytes:
        """Return *length* bytes at *at*, which the caller has checked to lie inside the file."""
        data = self.read_up_to(at, length)
        if len(data) < length:
            raise self.refusal("the log changed while it was read")
        return data

    def read_struct(self, layout: Struct, at: int) -> tuple[int, ...]:
        return layout.unpack(self.read(at, layout.size))

    def read_array(self, layout: Struct, at: int, count: int) -> Iterator[tuple[int, ...]]:
        """Yield *count* times what *layout* describes, beginning at *at*, holding one chunk."""
        per_chunk = _CHUNK_SIZE // layout.size
        for first in range(0, count, per_chunk):
            length = min(per_chunk, count - first) * layout.size
            yield from layout.iter_unpack(self.read(at + first * layout.size, length))

    def close(self) -> None:
        self._handle.close()


class _Processes:
    """The processes of a log; holds where each one lies and reads it when asked for.

    Raises:
        DamageError: When it is made or asked: the tables do not fit into the file.
    """

    def __init__(self, file: _LogFile, *, processes_at: int, strings_at: int) -> None:
        self._file = file
        self._strings_at = strings_at
        (self._string_count,) = file.read_struct(COUNT, strings_at)
        check_strings(self._string_count, at=strings_at, size=file.size)
        for (offset,) in file.read_array(COUNT, strings_at + COUNT.size, self._string_count):
            check_inside(strings_at + offset, COUNT.size, size=file.size, what="a text")
        self._places = dict(self._read_places(processes_at))

    def _read_places(self, table_at: int) -> Iterator[tuple[int, int]]:
        (count,) = self._file.read_struct(COUNT, table_at)
        check_processes(count, at=table_at, size=self._file.size)
        numbers_at = table_at + COUNT.size
        numbers = self._file.read_array(COUNT, numbers_at, count)
        offsets = self._file.read_array(COUNT, numbers_at + count * COUNT.size, count)
        for (number,), (offset,) in zip(numbers, offsets, strict=True):
            check_inside(table_at + offset, PROCESS.size, size=self._file.size, what="a process")
            yield number, table_at + offset

    def __contains__(self, number: int) -> bool:
        return number in self._places

    def read(self, number: int) -> ProcessSeen:
        entry = ProcessNumbers(*self._file.read_struct(PROCESS, self._places[number]))
        process = LogProcess(
            name=self._string(entry.name),
            pid=entry.pid,
            parent_pid=entry.parent_pid,
            image_path=self._string(entry.image_path),
            user=self._string(entry.user),
            command_line=self._string(entry.command_line),
            started=time_text(entry.start),
        )
        return ProcessSeen(number, process)

    def _string(self, number: int) -> str:
        if number >= self._string_count:
            raise DamageError("a process names a text that is not there; the log is damaged: save it again")
        (offset,) = self._file.read_struct(COUNT, self._strings_at + COUNT.size * (1 + number))
        at = self._strings_at + offset
        (size,) = self._file.read_struct(COUNT, at)
        check_string_size(size)
        check_inside(at + COUNT.size, size, size=self._file.size, what="a text")
        return string_text(self._file.read(at + COUNT.size, size))


class _PmlLog:
    """A PML log as a :class:`~sysdelta.application.ports.LogSource`.

    Raises:
        DamageError: When it is made: the log cannot be read.
    """

    def __init__(self, file: _LogFile) -> None:
        self._file = file
        self._header = parse_header(file.read_up_to(0, HEADER_SIZE), size=file.size)
        self._processes = _Processes(file, processes_at=self._header.processes_at, strings_at=self._header.strings_at)
        self._read = 0
        self._damaged = 0
        self._first_time_ns = self._find_first_time()

    @property
    def host(self) -> str | None:
        return self._header.host

    @property
    def first_time_ns(self) -> int | None:
        return self._first_time_ns

    @property
    def read(self) -> int:
        return self._read

    @property
    def damaged(self) -> int:
        return self._damaged

    def close(self) -> None:
        self._file.close()

    def items(self) -> Iterator[ProcessSeen | LogEvent]:
        """Yield the file and registry events in order, each process before its first one.

        Raises:
            LogFormatError: The log is damaged in more than one event, or it changed while it was read.
            StoreAccessError: The file cannot be read to the end.
        """
        self._read = 0
        self._damaged = 0
        seen: set[int] = set()
        for offset in self._event_offsets():
            self._read += 1
            event = self._event_or_none(offset)
            if event is None:
                continue
            if event.process not in seen:
                seen.add(event.process)
                yield self._process(event.process)
            yield event

    def _event_offsets(self) -> Iterator[int]:
        for offset, _ in self._file.read_array(EVENT_OFFSET, self._header.offsets_at, self._header.events):
            yield offset

    def _find_first_time(self) -> int | None:
        times = (self._time_or_none(offset) for offset in self._event_offsets())
        return next((time_ns for time_ns in times if time_ns is not None), None)

    def _time_or_none(self, offset: int) -> int | None:
        try:
            return filetime_ns(self._event_head(offset).filetime)
        except DamageError:
            return None

    def _process(self, number: int) -> ProcessSeen:
        try:
            return self._processes.read(number)
        except DamageError as exc:
            raise self._file.refusal(exc) from exc

    def _event_or_none(self, offset: int) -> LogEvent | None:
        """Return the event at *offset*; None for one of another class and for a damaged one, which is counted."""
        try:
            head = self._event_head(offset)
            return self._event(head) if concerns_changes(head) else None
        except DamageError:
            self._damaged += 1
            return None

    def _event_head(self, offset: int) -> EventHead:
        check_inside(offset, EVENT.size, size=self._file.size, what="an event")
        return parse_event_head(self._file.read(offset, EVENT.size), at=offset, size=self._file.size)

    def _event(self, head: EventHead) -> LogEvent:
        if head.process not in self._processes:
            raise DamageError("the event names a process that is not there")
        length = min(head.end - head.details_at, MAX_READ_DETAILS)
        details = self._file.read(head.details_at, length)
        return parse_event(head, details, self._extra(head.extra_at))

    def _extra(self, at: int) -> bytes:
        if not at:
            return b""
        (size,) = self._file.read_struct(EXTRA_SIZE, at)
        check_inside(at + EXTRA_SIZE.size, size, size=self._file.size, what="an extra block")
        return self._file.read(at + EXTRA_SIZE.size, size)


def open_pml(path: Path) -> LogSource:
    """Open a PML log.

    Args:
        path: The file.

    Returns:
        The log; the caller closes it.

    Raises:
        LogFormatError: The file is no PML log, is damaged, or was saved in a form that is not read.
        StoreAccessError: The file cannot be read, or is not a regular file.
    """
    file = _LogFile(path)
    try:
        return _PmlLog(file)
    except DamageError as exc:
        file.close()
        raise file.refusal(exc) from exc
    except BaseException:
        file.close()
        raise


__all__ = ["open_pml"]
