r"""Writes small Process Monitor logs, as PML and as CSV, from one description of the events.

The layout of a PML follows procmon-parser 0.4.0, MIT license, Copyright (c) [2020] [Ely Ronnen]. The tests have
that library read what is written here, so a mistake the writer shares with sysdelta's own reader shows.
"""

from __future__ import annotations

import csv
import struct
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import accumulate
from typing import TYPE_CHECKING, Final, TypedDict, Unpack

from sysdelta.domain.procmon import FILE_OPERATIONS, FILE_SUB_OPERATIONS, REGISTRY_OPERATIONS, EventDetail, LogProcess

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path

#: 2026-01-01T00:00:00Z as a Windows time.
NEW_YEAR: Final = 134_116_992_000_000_000
_FILETIME_1601: Final = datetime(1601, 1, 1)
_HEADER_SIZE: Final = 0x3A8
_EVENT: Final = struct.Struct("<IIIHHIQQIHHII")
_ONE_BYTE: Final = 0x8000

RESULT_CODES: Final[Mapping[str, int]] = {
    "SUCCESS": 0,
    "REPARSE": 0x104,
    "NOTIFY ENUM DIR": 0x10C,
    "FILE LOCKED WITH ONLY READERS": 0x12A,
    "FILE LOCKED WITH WRITERS": 0x12B,
    "BUFFER OVERFLOW": 0x80000005,
    "NO MORE FILES": 0x80000006,
    "NO MORE ENTRIES": 0x8000001A,
    "END OF FILE": 0xC0000011,
    "ACCESS DENIED": 0xC0000022,
    "NAME NOT FOUND": 0xC0000034,
    "NAME COLLISION": 0xC0000035,
    "PATH NOT FOUND": 0xC000003A,
    "SHARING VIOLATION": 0xC0000043,
    "FAST IO DISALLOWED": 0xC01C0004,
}
_OPEN_RESULTS: Final = ("Superseded", "Opened", "Created", "Overwritten", "Exists", "DoesNotExist")
_PROTECTIONS: Final[Mapping[str, int]] = {
    "PAGE_READONLY": 0x02,
    "PAGE_READWRITE": 0x04,
    "PAGE_WRITECOPY": 0x08,
    "PAGE_EXECUTE": 0x10,
    "PAGE_EXECUTE_READ": 0x20,
    "PAGE_EXECUTE_READWRITE": 0x40,
    "PAGE_READWRITE|PAGE_NOCACHE": 0x204,
}
_CONTROLS: Final[Mapping[str, int]] = {
    "FSCTL_SET_REPARSE_POINT": 0x900A4,
    "FSCTL_SET_SPARSE": 0x900C4,
    "FSCTL_SET_ZERO_DATA": 0x980C8,
    "FSCTL_SET_COMPRESSION": 0x9C040,
}
_RENAMES: Final = frozenset(
    {"SetRenameInformationFile", "SetRenameInformationEx", "SetRenameInformationExBypassAccessCheck"}
)

APP: Final = LogProcess(
    name="app.exe",
    pid=100,
    parent_pid=4,
    image_path="C:\\work\\app.exe",
    user="PC-ONE\\user",
    command_line='"C:\\work\\app.exe" --run',
    started="2026-01-01T00:00:00.0000000Z",
)
SYSTEM: Final = LogProcess(name="System", pid=4, parent_pid=0, image_path="System", user="NT AUTHORITY\\SYSTEM")


@dataclass(frozen=True, kw_only=True)
class EventSpec:
    """One event of a made-up recording.

    Attributes:
        operation: Process Monitor's name of the operation; ``Thread Create`` for one that concerns no file.
        path: Its path.
        result: Process Monitor's text of the result, or the code in hex.
        detail: What the reader is to find in the details.
        process: The position of its process in the list of processes, or any other number for a damaged log.
        filetime: When it happened.
        stack: How many return addresses the event holds.
        wide: Whether the path is written as UTF-16 although it is ASCII.
        numbers: Class, operation and sub-operation to write in place of the ones of *operation*.
        details: The details to write in place of the ones of *detail*.
        details_size: The size of the details the event claims.
        extra: The extra block to write in place of the one of *detail*.
        extra_offset: Where the event claims its extra block lies.
    """

    operation: str
    path: str = ""
    result: str = "SUCCESS"
    detail: EventDetail = field(default_factory=EventDetail)
    process: int = 0
    filetime: int = NEW_YEAR
    stack: int = 0
    wide: bool = False
    numbers: tuple[int, int, int] | None = None
    details: bytes | None = None
    details_size: int | None = None
    extra: bytes | None = None
    extra_offset: int | None = None


class Damage(TypedDict, total=False):
    """What to write wrongly; every key replaces the one number or text it names.

    ``string_size`` is the size every string claims, ``string_at`` and ``process_at`` where the last one claims
    to lie; ``event_at`` replaces the offset of the last event.
    """

    signature: bytes
    version: int
    is_64bit: int
    event_count: int
    events_at: int
    offsets_at: int
    processes_at: int
    strings_at: int
    icons_at: int
    header_size: int
    hosts_at: int
    string_count: int
    string_size: int
    string_at: int
    string_number: int
    process_count: int
    process_at: int
    event_at: int


def _u32(*values: int) -> bytes:
    return struct.pack(f"<{len(values)}I", *values)


def _u16(*values: int) -> bytes:
    return struct.pack(f"<{len(values)}H", *values)


def _utf16(text: str) -> bytes:
    return text.encode("utf-16-le", "surrogatepass")


def _text(text: str, *, wide: bool = False) -> tuple[int, bytes]:
    """Return the string info of a detail string and its bytes."""
    if text.isascii() and not wide:
        return _ONE_BYTE | len(text), text.encode("ascii")
    data = _utf16(text)
    return len(data) // 2, data


def _file_numbers(operation: str) -> tuple[int, int]:
    for number, name in FILE_OPERATIONS.items():
        if name == operation:
            return number, 0
    for number, names in FILE_SUB_OPERATIONS.items():
        for sub_number, name in names.items():
            if name == operation:
                return number, sub_number
    raise ValueError(operation)


def _numbers(spec: EventSpec) -> tuple[int, int, int]:
    """Return the class, operation and sub-operation of *spec*."""
    if spec.numbers is not None:
        return spec.numbers
    if spec.operation == "Thread Create":
        return 1, 3, 0
    for number, name in REGISTRY_OPERATIONS.items():
        if name == spec.operation:
            return 2, number, 0
    return 3, *_file_numbers(spec.operation)


def _registry_details(spec: EventSpec) -> bytes:
    info, path = _text(spec.path, wide=spec.wide)
    if spec.operation in {"RegLoadKey", "RegRenameKey"}:
        new_info, new = _text(spec.detail.new_path or "C:\\work\\app.hiv")
        return _u16(info, new_info) + path + new
    between = {
        "RegOpenKey": _u16(0) + _u32(0x20019),
        "RegCreateKey": _u16(0) + _u32(0x20019),
        "RegQueryKey": _u16(0) + _u32(16, 2),
        "RegQueryValue": _u16(0) + _u32(16, 2),
        "RegEnumValue": _u16(0) + _u32(16, 0, 1),
        "RegEnumKey": _u16(0) + _u32(16, 0, 0),
        "RegSetInfoKey": _u16(0) + _u32(0, 0) + _u16(0, 0),
        "RegSetValue": _u16(0) + _u32(4, 4, 4),
    }.get(spec.operation, b"")
    data = _u32(1) if spec.operation == "RegSetValue" else b""
    return _u16(info) + between + path + data


def _fixed_part(spec: EventSpec) -> bytes:
    fixed = bytearray(60)
    detail = spec.detail
    if spec.operation == "CreateFile":
        struct.pack_into("<I", fixed, 0x14, 2 << 24 | 0x20 | (0x1000 if detail.delete_on_close else 0))
    elif spec.operation in {"ReadFile", "WriteFile"}:
        struct.pack_into("<I", fixed, 0x04, 0x20000 | (0x2 if detail.paging else 0))
    elif spec.operation == "CreateFileMapping" and detail.page_protection is not None:
        struct.pack_into("<I", fixed, 0x10, _PROTECTIONS[detail.page_protection])
    elif spec.operation == "FileSystemControl" and detail.control is not None:
        struct.pack_into("<I", fixed, 0x1C, _CONTROLS.get(detail.control) or int(detail.control, 16))
    return bytes(fixed)


def _after_path(spec: EventSpec) -> bytes:
    detail = spec.detail
    if spec.operation == "CreateFile":
        return _u32(0x120089, 0)
    if spec.operation == "QueryDirectory":
        return _u16(0)
    if spec.operation == "SetDispositionInformationFile":
        return bytes((bool(detail.delete), 0, 0, 0))
    if spec.operation == "SetDispositionInformationEx":
        # The second flag asks for POSIX semantics and does not delete by itself.
        return _u32(0x2 | bool(detail.delete))
    if spec.operation in _RENAMES or spec.operation == "SetLinkInformationFile":
        name = _utf16(detail.new_path or "")
        return bytes(16) + _u32(len(name)) + name
    return b""


def _details(spec: EventSpec) -> bytes:
    if spec.details is not None:
        return spec.details
    event_class, _, sub_operation = _numbers(spec)
    if event_class == 1:
        return _u32(1)
    if event_class == 2:
        return _registry_details(spec)
    info, path = _text(spec.path, wide=spec.wide)
    fixed = _fixed_part(spec)
    if spec.operation == "QueryDirectory":
        fixed = fixed[:0x20] + _u32(1) + fixed[0x24:]
    return bytes((sub_operation, 0, 0, 0)) + fixed + _u16(info, 0) + path + _after_path(spec)


def _extra(spec: EventSpec) -> bytes:
    if spec.extra is not None:
        return spec.extra
    if spec.operation == "CreateFile" and spec.detail.open_result is not None:
        return _u32(_OPEN_RESULTS.index(spec.detail.open_result))
    if spec.operation == "RegCreateKey":
        return _u32(0x20019, 1 if spec.detail.key_created else 2)
    return b""


def _result_code(text: str) -> int:
    return int(text, 16) if text.startswith("0x") else RESULT_CODES[text]


def event_bytes(spec: EventSpec) -> bytes:
    """Return *spec* as a PML holds it, its extra block some bytes behind it."""
    event_class, operation, _ = _numbers(spec)
    details = _details(spec)
    extra = _extra(spec)
    size = _EVENT.size + 8 * spec.stack + len(details)
    extra_offset = size + 5 if extra else 0
    head = _EVENT.pack(
        spec.process,
        200,
        event_class,
        operation,
        0,
        0,
        10,
        spec.filetime,
        _result_code(spec.result),
        spec.stack,
        0,
        len(details) if spec.details_size is None else spec.details_size,
        extra_offset if spec.extra_offset is None else spec.extra_offset,
    )
    stack = b"".join(struct.pack("<Q", 0xFFFFF80000000000 + frame) for frame in range(spec.stack))
    block = bytes(5) + _u16(len(extra)) + extra if extra else b""
    return head + stack + details + block


def _strings(texts: Sequence[str], damage: Damage) -> bytes:
    entries = [_utf16(text) + bytes(2) for text in texts]
    body = bytearray()
    offsets: list[int] = []
    for entry in entries:
        offsets.append(4 + 4 * len(entries) + len(body))
        body += _u32(damage.get("string_size", len(entry))) + entry
    offsets[-1] = damage.get("string_at", offsets[-1])
    return _u32(damage.get("string_count", len(entries)), *offsets) + body


def _filetime(started: str) -> int:
    if not started:
        return 0
    moment = datetime.fromisoformat(started.removesuffix("Z")[:26])
    return (moment - _FILETIME_1601) // timedelta(microseconds=1) * 10


def _processes(processes: Sequence[LogProcess], texts: list[str], damage: Damage) -> bytes:
    """Return the process table; append the strings it names to *texts*."""

    numbers = {text: position for position, text in enumerate(texts)}

    def number(text: str) -> int:
        if text not in numbers:
            numbers[text] = len(texts)
            texts.append(text)
        return damage.get("string_number", numbers[text])

    entries: list[bytes] = []
    for index, process in enumerate(processes):
        ids = _u32(index, process.pid or 0, process.parent_pid or 0, 0)
        session = struct.pack("<QIIQQII", 0x3E7, 1, 0, _filetime(process.started), 0, 0, 1)
        names = ("Medium", process.user, process.name, process.image_path, process.command_line, "", "1.0", "")
        entries.append(ids + session + _u32(*map(number, names)) + struct.pack("<IIQI", 0, 0, 0, 0))
    start = 4 + 8 * len(entries)
    offsets = list(accumulate(map(len, entries[:-1]), initial=start))
    offsets[-1] = damage.get("process_at", offsets[-1])
    count = damage.get("process_count", len(entries))
    return _u32(count, *range(len(entries)), *offsets) + b"".join(entries)


def _write_header(host: str, count: int, tables: Mapping[str, int], damage: Damage) -> bytes:
    header = bytearray(_HEADER_SIZE)
    header[0:4] = damage.get("signature", b"PML_")
    struct.pack_into("<II", header, 4, damage.get("version", 9), damage.get("is_64bit", 1))
    name = _utf16(host)[:0x20]
    header[0x0C : 0x0C + len(name)] = name
    struct.pack_into("<I", header, 0x234, damage.get("event_count", count))
    struct.pack_into(
        "<5Q",
        header,
        0x240,
        damage.get("events_at", tables["events"]),
        damage.get("offsets_at", tables["offsets"]),
        damage.get("processes_at", tables["processes"]),
        damage.get("strings_at", tables["strings"]),
        damage.get("icons_at", tables["icons"]),
    )
    struct.pack_into(
        "<2Q", header, 0x398, damage.get("header_size", _HEADER_SIZE), damage.get("hosts_at", tables["hosts"])
    )
    return bytes(header)


def write_pml(
    path: Path,
    *,
    processes: Sequence[LogProcess],
    events: Iterable[EventSpec],
    host: str = "PC-ONE",
    **damage: Unpack[Damage],
) -> Path:
    """Write a PML log and return *path*.

    Args:
        path: The file to write.
        processes: Its processes; an event names one by its position.
        events: Its events, in order.
        host: The computer name in the header.
        **damage: What to write wrongly.
    """
    offsets: list[int] = []
    body = bytearray(_HEADER_SIZE)
    for spec in events:
        offsets.append(len(body))
        body += event_bytes(spec)
    if "event_at" in damage:
        offsets[-1] = damage["event_at"]
    texts: list[str] = []
    process_table = _processes(processes, texts, damage)
    tables = {"events": _HEADER_SIZE, "offsets": len(body)}
    body += b"".join(struct.pack("<IB", offset, 0) for offset in offsets)
    for name, data in (
        ("processes", process_table),
        ("strings", _strings(texts, damage)),
        ("icons", _u32(0)),
        ("hosts", _u32(0, 0)),
    ):
        tables[name] = len(body)
        body += data
    body[:_HEADER_SIZE] = _write_header(host, len(offsets), tables, damage)
    path.write_bytes(body)
    return path


def _csv_detail(spec: EventSpec) -> str:
    """Return the Detail column of *spec* the way Process Monitor words it."""
    detail = spec.detail
    parts: list[str] = []
    if spec.operation == "CreateFile":
        options = "Synchronous IO Non-Alert" + (", Delete On Close" if detail.delete_on_close else "")
        parts += [
            "Desired Access: Generic Read",
            "Disposition: Create",
            f"Options: {options}",
            "ShareMode: Read, Write",
        ]
        parts += [f"OpenResult: {detail.open_result}"] if detail.open_result else []
    elif spec.operation in {"ReadFile", "WriteFile"}:
        parts += ["Offset: 0", "Length: 3"]
        parts += ["I/O Flags: Non-cached, Paging I/O"] if detail.paging else []
        parts.append("Priority: Normal")
    elif spec.operation == "CreateFileMapping":
        parts.append("SyncType: SyncTypeCreateSection")
        parts += [f"PageProtection: {detail.page_protection}"] if detail.page_protection else []
    elif spec.operation == "FileSystemControl":
        parts += [f"Control: {detail.control}"] if detail.control else []
    elif spec.operation == "SetDispositionInformationFile":
        parts.append(f"Delete: {bool(detail.delete)}")
    elif spec.operation == "SetDispositionInformationEx":
        parts.append(
            "Flags: " + ("FILE_DISPOSITION_DELETE, " if detail.delete else "") + "FILE_DISPOSITION_POSIX_SEMANTICS"
        )
    elif spec.operation == "RegRenameKey":
        parts.append(f"New Name: {detail.new_path}")
    elif spec.operation == "RegCreateKey":
        disposition = "REG_CREATED_NEW_KEY" if detail.key_created else "REG_OPENED_EXISTING_KEY"
        parts += ["Desired Access: Read", f"Disposition: {disposition}"]
    elif detail.new_path is not None:
        parts += ["ReplaceIfExists: False", f"FileName: {detail.new_path}"]
    return ", ".join(parts)


def _csv_row(spec: EventSpec, process: LogProcess) -> dict[str, str]:
    moment = _FILETIME_1601 + timedelta(seconds=spec.filetime // 10_000_000)
    clock = moment.strftime("%I:%M:%S").lstrip("0")
    half = "PM" if moment.hour >= 12 else "AM"
    return {
        "Time of Day": f"{clock}.{spec.filetime % 10_000_000:07d} {half}",
        "Date & Time": f"{moment.month}/{moment.day}/{moment.year} {clock} {half}",
        "Process Name": process.name,
        "PID": "" if process.pid is None else str(process.pid),
        "Operation": spec.operation,
        "Path": spec.path,
        "Result": spec.result,
        "Detail": _csv_detail(spec),
        "User": process.user,
        "Command Line": process.command_line,
        "Image Path": process.image_path,
    }


def write_csv_log(
    path: Path, *, processes: Sequence[LogProcess], events: Iterable[EventSpec], columns: Sequence[str]
) -> Path:
    """Write the recording :func:`write_pml` writes as Process Monitor's CSV, and return *path*.

    Args:
        path: The file to write.
        processes: The processes of the recording.
        events: Its events, in order.
        columns: The columns of the file, in order.
    """
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, columns, extrasaction="ignore", quoting=csv.QUOTE_ALL)
        writer.writeheader()
        for spec in events:
            writer.writerow(_csv_row(spec, processes[spec.process]))
    return path


__all__ = [
    "APP",
    "NEW_YEAR",
    "RESULT_CODES",
    "SYSTEM",
    "Damage",
    "EventSpec",
    "event_bytes",
    "write_csv_log",
    "write_pml",
]
