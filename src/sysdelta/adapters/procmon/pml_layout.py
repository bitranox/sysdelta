r"""The layout of a PML log, Process Monitor's own format: where the numbers and texts lie and what they mean.

Everything here works on bytes already read; :mod:`sysdelta.adapters.procmon.pml` reads them. All numbers are little
endian. Only version 9 from a 64-bit Windows is known; a 32-bit log has other sizes.

The layout follows procmon-parser 0.4.0, MIT license, Copyright (c) [2020] [Ely Ronnen]. The names a rename or a link
gives and the flags of a disposition, which that library leaves out, are decoded here from the same details.

Example:
    >>> parse_header(b"PMC_", size=4)
    Traceback (most recent call last):
        ...
    sysdelta.adapters.procmon.pml_layout.DamageError: not a Process Monitor log (PML)
"""

from __future__ import annotations

import struct
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, NamedTuple

from ...domain.procmon import (
    FILE_OPERATIONS,
    FILE_SUB_OPERATIONS,
    REGISTRY_OPERATIONS,
    EventDetail,
    LogEvent,
    control_name,
)
from ...domain.registry import filetime_ns

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

HEADER_SIZE: Final = 0x3A8
_SIGNATURE: Final = b"PML_"
_VERSION: Final = 9
_HOST: Final = slice(0x0C, 0x2C)

#: An event names its place with 32 bits, so nothing behind this size can be reached.
_MAX_FILE_SIZE: Final = 4 * 1024**3
#: Details are at most this long; Process Monitor's longest (an environment, a directory listing) are far below it.
_MAX_DETAILS: Final = 16 * 1024**2
#: As much of the details as is read: two texts of 32,767 characters and the numbers around them need half of it.
MAX_READ_DETAILS: Final = 256 * 1024
#: A command line, the longest text of a process, has at most 32,767 characters.
_MAX_STRING_SIZE: Final = 128 * 1024
#: Far above what Windows can start in one recording; the reader holds a number per process.
_MAX_PROCESSES: Final = 1_000_000
#: A string takes its place in the table and its size; a process the numbers :data:`PROCESS` reads and more.
_MIN_STRING_SIZE: Final = 8
_MIN_PROCESS_SIZE: Final = 100

COUNT: Final = struct.Struct("<I")
#: A place in the array of the events: the offset and a byte of flags.
EVENT_OFFSET: Final = struct.Struct("<IB")
#: Skipped are the index, 4 unknown bytes, logon, session, 4 unknown bytes, the end, virtualised and 64-bit, and the
#: numbers of the texts integrity (before the user), company, version and description (behind the command line).
PROCESS: Final = struct.Struct("<4x2I 4x8x4x4x Q 8x4x4x 4x4I12x")
#: Process index, thread, class, operation, 2 + 4 unknown bytes, duration, time, result, depth of the stack, 4 unknown
#: bytes, size of the details, offset of the extra block from the start of the event.
EVENT: Final = struct.Struct("<IIIHHIQQIHHII")
EXTRA_SIZE: Final = struct.Struct("<H")
_STACK_FRAME_SIZE: Final = 8

_REGISTRY_CLASS: Final = 2
_FILE_CLASS: Final = 3
_CREATE_FILE: Final = 20
_CREATE_KEY: Final = 1
_KEY_CREATED: Final = 1

#: What Process Monitor writes for an operation, and for an open result, it has no name for.
_UNKNOWN: Final = "<Unknown>"
_UNKNOWN_OPEN_RESULT: Final = "<unknown>"

_FILETIME_START: Final = datetime(1601, 1, 1, tzinfo=UTC)
_TICKS_PER_SECOND: Final = 10_000_000
#: The last Windows time of the year 9999, the last one a date can be made of.
_LAST_FILETIME: Final = 2_650_467_743_999_999_999

#: Process Monitor's texts of the results that decide what an event did, or that say why it failed.
_RESULTS: Final[Mapping[int, str]] = MappingProxyType(
    {
        0x00000000: "SUCCESS",
        0x00000104: "REPARSE",
        0x0000010C: "NOTIFY ENUM DIR",
        0x0000012A: "FILE LOCKED WITH ONLY READERS",
        0x0000012B: "FILE LOCKED WITH WRITERS",
        0x80000005: "BUFFER OVERFLOW",
        0x80000006: "NO MORE FILES",
        0x8000001A: "NO MORE ENTRIES",
        0xC0000011: "END OF FILE",
        0xC0000022: "ACCESS DENIED",
        0xC0000034: "NAME NOT FOUND",
        0xC0000035: "NAME COLLISION",
        0xC000003A: "PATH NOT FOUND",
        0xC0000043: "SHARING VIOLATION",
        0xC01C0004: "FAST IO DISALLOWED",
    }
)
_OPEN_RESULTS: Final[Mapping[int, str]] = MappingProxyType(
    dict(enumerate(("Superseded", "Opened", "Created", "Overwritten", "Exists", "DoesNotExist")))
)
#: The protection of a mapping by its bit; the first bit that is set gives the name.
_PROTECTIONS: Final = (
    (0x02, "PAGE_READONLY"),
    (0x04, "PAGE_READWRITE"),
    (0x08, "PAGE_WRITECOPY"),
    (0x10, "PAGE_EXECUTE"),
    (0x20, "PAGE_EXECUTE_READ"),
    (0x40, "PAGE_EXECUTE_READWRITE"),
)
_NO_CACHE: Final = 0x200
_DELETE_ON_CLOSE: Final = 0x1000
#: "Paging I/O" and "Synchronous Paging I/O".
_PAGING: Final = 0x02 | 0x40

#: Bit 15 of a string info: one byte per character; the other bits count the characters.
_ONE_BYTE: Final = 0x8000

#: How many bytes lie between a registry event's string info and its path, by operation; none for the others.
_REGISTRY_GAPS: Final[Mapping[str, int]] = MappingProxyType(
    {
        # The string info of the hive's file, which stands behind the path.
        "RegLoadKey": 2,
        "RegOpenKey": 6,
        "RegCreateKey": 6,
        "RegQueryKey": 10,
        "RegQueryValue": 10,
        "RegEnumValue": 14,
        "RegEnumKey": 14,
        "RegSetInfoKey": 14,
        "RegSetValue": 14,
    }
)
_RENAME_KEY: Final = "RegRenameKey"

_NOT_CLOSED: Final = "the log was not closed cleanly: open it in Process Monitor and save it again"
_OUTSIDE: Final = "lies outside the file; the log is damaged or cut off: save it again"


class DamageError(Exception):
    """A number or text of the log cannot be right; the message says which, without the file's name."""


class Header(NamedTuple):
    """What the header says: the computer, how many events there are, and where the tables begin.

    Example:
        >>> Header(host=None, events=0, offsets_at=936, processes_at=936, strings_at=948).events
        0
    """

    host: str | None
    events: int
    offsets_at: int
    processes_at: int
    strings_at: int


class ProcessNumbers(NamedTuple):
    """What the entry of a process holds, in the order of :data:`PROCESS`; the last four are numbers of texts."""

    pid: int
    parent_pid: int
    start: int
    user: int
    name: int
    image_path: int
    command_line: int


class EventHead(NamedTuple):
    """The numbers of one event that decide where the rest of it lies and what it means.

    ``details_at`` and ``end`` are offsets in the file: the details lie between them. ``extra_at`` is the offset of
    the extra block, 0 when there is none that says something about a change.
    """

    process: int
    event_class: int
    operation: int
    filetime: int
    result: int
    details_at: int
    end: int
    extra_at: int


def parse_header(data: bytes, *, size: int) -> Header:
    """Read the header of a log.

    Args:
        data: The first :data:`HEADER_SIZE` bytes of the file, or all of a shorter one.
        size: The size of the file.

    Returns:
        The header; its tables begin inside the file and its events fit into it.

    Raises:
        DamageError: The file is no log, one that is not read, or its numbers cannot be right.
    """
    if not data.startswith(_SIGNATURE):
        raise DamageError("not a Process Monitor log (PML)")
    if len(data) < HEADER_SIZE:
        raise DamageError(_NOT_CLOSED)
    version, is_64bit = struct.unpack_from("<2I", data, 0x04)
    _check_kind(version=version, is_64bit=is_64bit, size=size)
    (events,) = COUNT.unpack_from(data, 0x234)
    events_at, offsets_at, processes_at, strings_at, icons_at = struct.unpack_from("<5Q", data, 0x240)
    header_size, hosts_at = struct.unpack_from("<2Q", data, 0x398)
    # Process Monitor fills these in when it closes the log.
    if header_size != HEADER_SIZE or 0 in {events_at, offsets_at, processes_at, strings_at, icons_at, hosts_at}:
        raise DamageError(_NOT_CLOSED)
    check_count(events, limit=size // EVENT.size, what="events")
    check_inside(events_at, 0, size=size, what="the events")
    check_inside(offsets_at, events * EVENT_OFFSET.size, size=size, what="the list of the events")
    check_inside(processes_at, COUNT.size, size=size, what="the list of the processes")
    check_inside(strings_at, COUNT.size, size=size, what="the list of the texts")
    return Header(_utf16(data[_HOST]) or None, events, offsets_at, processes_at, strings_at)


def _check_kind(*, version: int, is_64bit: int, size: int) -> None:
    if version != _VERSION:
        msg = f"version {version} of the format is not read: save it again with a current Process Monitor or as CSV"
        raise DamageError(msg)
    if not is_64bit:
        raise DamageError("a log of a 32-bit Windows is not read: open it in Process Monitor and save it as CSV")
    if size > _MAX_FILE_SIZE:
        raise DamageError("the log is larger than 4 GiB: split the recording or save it as CSV")


def check_inside(start: int, length: int, *, size: int, what: str) -> None:
    """Refuse a part of the log that does not lie between the header and the end of the file.

    Example:
        >>> check_inside(1000, 8, size=1008, what="a text")
        >>> check_inside(1001, 8, size=1008, what="a text")
        Traceback (most recent call last):
            ...
        sysdelta.adapters.procmon.pml_layout.DamageError: a text lies outside the file; ...
    """
    if start < HEADER_SIZE or start + length > size:
        msg = f"{what} {_OUTSIDE}"
        raise DamageError(msg)


def check_count(count: int, *, limit: int, what: str) -> None:
    """Refuse a count of *what* above *limit*, before anything is read or held for it."""
    if count > limit:
        msg = f"the log claims more {what} than it can hold ({count}); it is damaged or cut off: save it again"
        raise DamageError(msg)


def check_strings(count: int, *, at: int, size: int) -> None:
    """Refuse a list of *count* texts beginning at *at* that a file of *size* bytes cannot hold."""
    check_count(count, limit=size // _MIN_STRING_SIZE, what="texts")
    check_inside(at, COUNT.size * (1 + count), size=size, what="the list of the texts")


def check_processes(count: int, *, at: int, size: int) -> None:
    """Refuse a list of *count* processes beginning at *at* that a file of *size* bytes cannot hold."""
    check_count(count, limit=min(_MAX_PROCESSES, size // _MIN_PROCESS_SIZE), what="processes")
    check_inside(at, COUNT.size * (1 + 2 * count), size=size, what="the list of the processes")


def check_string_size(size: int) -> None:
    """Refuse the size in bytes of a text of a process that no such text has."""
    if size > _MAX_STRING_SIZE:
        raise DamageError("a text is longer than any Process Monitor writes; the log is damaged: save it again")
    if size % 2:
        raise DamageError("a text is not UTF-16; the log is damaged: save it again")


def string_text(data: bytes) -> str:
    r"""Return a text of a process, up to its closing NUL.

    Example:
        >>> string_text(b"a\0p\0p\0\0\0")
        'app'
    """
    return _utf16(data)


def _utf16(data: bytes) -> str:
    # A name on Windows is any run of 16-bit numbers; surrogatepass keeps one that is no valid text as it is.
    try:
        return data.decode("utf-16-le", "surrogatepass").partition("\0")[0]
    except UnicodeDecodeError:
        raise DamageError("a text is not UTF-16") from None


def time_text(filetime: int) -> str:
    """Return a Windows time as ISO UTC text, empty for one that is not set or that no date can be made of.

    Example:
        >>> time_text(116444736000000000)
        '1970-01-01T00:00:00.0000000Z'
        >>> time_text(0)
        ''
    """
    if not has_time(filetime):
        return ""
    seconds, ticks = divmod(filetime, _TICKS_PER_SECOND)
    moment = _FILETIME_START + timedelta(seconds=seconds)
    # All seven digits, as Process Monitor shows them: a datetime holds only six.
    return f"{moment:%Y-%m-%dT%H:%M:%S}.{ticks:07d}Z"


def has_time(filetime: int) -> bool:
    """Return whether *filetime* is set and a date can be made of it."""
    return 0 < filetime <= _LAST_FILETIME


def parse_event_head(data: bytes, *, at: int, size: int) -> EventHead:
    """Read the numbers of the event at *at*.

    Args:
        data: The first ``EVENT.size`` bytes of the event.
        at: The offset of the event in the file.
        size: The size of the file.

    Raises:
        DamageError: The details or the extra block do not lie inside the file, or the event has no time.
    """
    numbers = EVENT.unpack(data)
    process, _, event_class, operation = numbers[:4]
    filetime, result, depth, _, details_size, extra_offset = numbers[7:]
    details_at = at + EVENT.size + depth * _STACK_FRAME_SIZE
    if details_size > _MAX_DETAILS:
        raise DamageError("the details are too long")
    check_inside(details_at, details_size, size=size, what="an event")
    if not has_time(filetime):
        raise DamageError("the event has no time")
    end = details_at + details_size
    extra_at = 0
    if extra_offset and (event_class, operation) in {(_FILE_CLASS, _CREATE_FILE), (_REGISTRY_CLASS, _CREATE_KEY)}:
        extra_at = at + extra_offset
        if extra_at < end:
            raise DamageError("the extra block lies inside the event")
        check_inside(extra_at, EXTRA_SIZE.size, size=size, what="an extra block")
    return EventHead(process, event_class, operation, filetime, result, details_at, end, extra_at)


def concerns_changes(head: EventHead) -> bool:
    """Return whether *head* is a file or registry event; the others change neither."""
    return head.event_class in {_REGISTRY_CLASS, _FILE_CLASS}


def parse_event(head: EventHead, details: bytes, extra: bytes) -> LogEvent:
    """Decode a file or registry event.

    Args:
        head: Its numbers.
        details: Its details, at most :data:`MAX_READ_DETAILS` bytes of them.
        extra: The data of its extra block, empty when ``head.extra_at`` is 0.

    Raises:
        DamageError: The details end before a number or a text they claim.
    """
    decode = _file_event if head.event_class == _FILE_CLASS else _registry_event
    try:
        operation, path, detail = decode(head.operation, details, extra)
    except struct.error:
        raise DamageError("the details are too short") from None
    return LogEvent(
        process=head.process,
        operation=operation,
        path=path,
        result=_RESULTS.get(head.result) or f"0x{head.result:X}",
        detail=detail,
        time=time_text(head.filetime),
        time_ns=filetime_ns(head.filetime),
    )


def _slice(data: bytes, start: int, length: int) -> bytes:
    if start + length > len(data):
        raise DamageError("a text is longer than the details")
    return data[start : start + length]


def _detail_text(details: bytes, start: int, info: int) -> tuple[str, int]:
    """Return the text at *start* that the string info *info* describes, and where it ends."""
    count = info & ~_ONE_BYTE
    if not info & _ONE_BYTE:
        end = start + 2 * count
        return _utf16(_slice(details, start, 2 * count)), end
    try:
        return _slice(details, start, count).decode("ascii"), start + count
    except UnicodeDecodeError:
        raise DamageError("a text of one byte per character is not ASCII") from None


def _registry_event(number: int, details: bytes, extra: bytes) -> tuple[str, str, EventDetail]:
    operation = REGISTRY_OPERATIONS.get(number, _UNKNOWN)
    (info,) = struct.unpack_from("<H", details)
    if operation == _RENAME_KEY:
        (new_info,) = struct.unpack_from("<H", details, 2)
        path, end = _detail_text(details, 4, info)
        return operation, path, EventDetail(new_path=_detail_text(details, end, new_info)[0])
    path, _ = _detail_text(details, 2 + _REGISTRY_GAPS.get(operation, 0), info)
    if number == _CREATE_KEY and extra:
        (disposition,) = struct.unpack_from("<I", extra, 4)
        return operation, path, EventDetail(key_created=disposition == _KEY_CREATED)
    return operation, path, EventDetail()


#: File details: the sub-operation and 3 bytes, a fixed part, the string info of the path and 2 bytes, the path.
_FIXED_AT: Final = 4
_PATH_INFO_AT: Final = 64
_PATH_AT: Final = 68


def _file_event(number: int, details: bytes, extra: bytes) -> tuple[str, str, EventDetail]:
    (info,) = struct.unpack_from("<H", details, _PATH_INFO_AT)
    path, end = _detail_text(details, _PATH_AT, info)
    operation = _file_operation(number, details[0])
    decode = _FILE_DETAILS.get(operation)
    if decode is None:
        return operation, path, EventDetail()
    return operation, path, decode(details[_FIXED_AT:_PATH_INFO_AT], details[end:], extra)


def _file_operation(number: int, sub_number: int) -> str:
    names = FILE_SUB_OPERATIONS.get(number)
    if names is None or sub_number == 0:
        return FILE_OPERATIONS.get(number, _UNKNOWN)
    return names.get(sub_number, _UNKNOWN)


def _create_file(fixed: bytes, _rest: bytes, extra: bytes) -> EventDetail:
    (options,) = struct.unpack_from("<I", fixed, 0x14)
    open_result = _OPEN_RESULTS.get(COUNT.unpack_from(extra)[0], _UNKNOWN_OPEN_RESULT) if extra else None
    return EventDetail(open_result=open_result, delete_on_close=bool(options & _DELETE_ON_CLOSE))


def _read_or_write(fixed: bytes, _rest: bytes, _extra: bytes) -> EventDetail:
    (flags,) = struct.unpack_from("<I", fixed, 0x04)
    return EventDetail(paging=bool(flags & _PAGING))


def _create_mapping(fixed: bytes, _rest: bytes, _extra: bytes) -> EventDetail:
    (protection,) = struct.unpack_from("<I", fixed, 0x10)
    name = next((name for bit, name in _PROTECTIONS if protection & bit), None)
    if name is not None and protection & _NO_CACHE:
        name = f"{name}|PAGE_NOCACHE"
    return EventDetail(page_protection=name)


def _control(fixed: bytes, _rest: bytes, _extra: bytes) -> EventDetail:
    (code,) = struct.unpack_from("<I", fixed, 0x1C)
    return EventDetail(control=control_name(code))


def _new_name(_fixed: bytes, rest: bytes, _extra: bytes) -> EventDetail:
    # Whether to replace and 7 bytes, the root's handle, the size of the name in bytes, the name.
    (name_size,) = struct.unpack_from("<I", rest, 0x10)
    return EventDetail(new_path=_utf16(_slice(rest, 0x14, name_size)))


def _disposition(_fixed: bytes, rest: bytes, _extra: bytes) -> EventDetail:
    return EventDetail(delete=bool(struct.unpack_from("<B", rest)[0]))


def _disposition_flags(_fixed: bytes, rest: bytes, _extra: bytes) -> EventDetail:
    return EventDetail(delete=bool(COUNT.unpack_from(rest)[0] & 1))


#: How to read the details of the operations that say more than their path; called with the fixed part, what follows
#: the path, and the extra block.
_FILE_DETAILS: Final[Mapping[str, Callable[[bytes, bytes, bytes], EventDetail]]] = MappingProxyType(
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
    }
)


__all__ = [
    "COUNT",
    "EVENT",
    "EVENT_OFFSET",
    "EXTRA_SIZE",
    "HEADER_SIZE",
    "MAX_READ_DETAILS",
    "PROCESS",
    "DamageError",
    "EventHead",
    "Header",
    "ProcessNumbers",
    "check_inside",
    "check_processes",
    "check_string_size",
    "check_strings",
    "concerns_changes",
    "has_time",
    "parse_event",
    "parse_event_head",
    "parse_header",
    "string_text",
    "time_text",
]
