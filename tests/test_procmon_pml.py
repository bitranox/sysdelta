r"""The reader of Process Monitor's PML logs, on made-up logs from ``pml_writer``."""

from __future__ import annotations

import importlib
import os
import struct
import sys
import tracemalloc
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

import pytest
from pml_writer import APP, NEW_YEAR, RESULT_CODES, SYSTEM, EventSpec, event_bytes, write_csv_log, write_pml

from sysdelta.adapters.procmon.pml import open_pml
from sysdelta.adapters.procmon.pml_layout import (
    DamageError,
    check_inside,
    check_processes,
    parse_event_head,
    parse_header,
)
from sysdelta.domain.errors import LogFormatError, StoreAccessError
from sysdelta.domain.procmon import EventDetail, LogEvent, LogProcess, ProcessSeen

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from typing import BinaryIO

    from pml_writer import Damage

pytestmark = pytest.mark.os_agnostic

_FILE = "C:\\work\\a.txt"
_OTHER = "C:\\work\\b, c.txt"
_WIDE = "C:\\work\\\u03b1\u4e2d\U0001f600.txt"
_KEY = "HKLM\\SOFTWARE\\work"
#: The most memory a hostile log may make the reader hold.
_PEAK_LIMIT = 4 * 1024 * 1024
_HEADER_SIZE = 0x3A8


def _spec(operation: str, path: str = _FILE, detail: EventDetail | None = None, *, stack: int = 0) -> EventSpec:
    return EventSpec(operation=operation, path=path, detail=detail or EventDetail(), stack=stack)


#: Every rule of the details, every length of the part between a registry event's string info and its path,
#: both spellings of a path, with and without a stack.
_RECORDING: tuple[EventSpec, ...] = (
    _spec("CreateFile", detail=EventDetail(open_result="Created"), stack=7),
    _spec("CreateFile", detail=EventDetail(open_result="Superseded", delete_on_close=True)),
    _spec("CreateFile", detail=EventDetail(open_result="Overwritten")),
    _spec("CreateFile", _WIDE, EventDetail(open_result="Opened"), stack=1),
    _spec("CreateFile", detail=EventDetail(open_result="Exists")),
    _spec("CreateFile", detail=EventDetail(open_result="DoesNotExist")),
    EventSpec(operation="CreateFile", path=_FILE, result="NAME NOT FOUND"),
    EventSpec(operation="WriteFile", path=_FILE, wide=True, stack=3),
    _spec("WriteFile", detail=EventDetail(paging=True)),
    _spec("ReadFile", detail=EventDetail(paging=True)),
    _spec("ReadFile"),
    _spec("CreateFileMapping", detail=EventDetail(page_protection="PAGE_READONLY")),
    _spec("CreateFileMapping", detail=EventDetail(page_protection="PAGE_READWRITE")),
    _spec("CreateFileMapping", detail=EventDetail(page_protection="PAGE_WRITECOPY")),
    _spec("CreateFileMapping", detail=EventDetail(page_protection="PAGE_EXECUTE")),
    _spec("CreateFileMapping", detail=EventDetail(page_protection="PAGE_EXECUTE_READ")),
    _spec("CreateFileMapping", detail=EventDetail(page_protection="PAGE_EXECUTE_READWRITE")),
    _spec("CreateFileMapping", detail=EventDetail(page_protection="PAGE_READWRITE|PAGE_NOCACHE")),
    _spec("CreateFileMapping"),
    _spec("FileSystemControl", detail=EventDetail(control="FSCTL_SET_ZERO_DATA")),
    _spec("FileSystemControl", detail=EventDetail(control="0x900a8")),
    _spec("SetRenameInformationFile", detail=EventDetail(new_path=_OTHER), stack=2),
    _spec("SetRenameInformationEx", detail=EventDetail(new_path=_WIDE)),
    _spec("SetRenameInformationExBypassAccessCheck", detail=EventDetail(new_path=_OTHER)),
    _spec("SetLinkInformationFile", detail=EventDetail(new_path=f"\\??\\{_OTHER}")),
    _spec("SetDispositionInformationFile", detail=EventDetail(delete=True)),
    _spec("SetDispositionInformationFile", detail=EventDetail(delete=False)),
    _spec("SetDispositionInformationEx", detail=EventDetail(delete=True)),
    _spec("SetDispositionInformationEx", detail=EventDetail(delete=False)),
    _spec("SetEndOfFileInformationFile"),
    _spec("QueryDirectory", "C:\\work"),
    _spec("QueryBasicInformationFile"),
    _spec("SetSecurityFile"),
    _spec("CloseFile", ""),
    _spec("PlugAndPlay"),
    _spec("SetInformationFile"),
    _spec("RegOpenKey", _KEY),
    _spec("RegCreateKey", _KEY, EventDetail(key_created=True), stack=5),
    _spec("RegCreateKey", _KEY),
    _spec("RegQueryKey", _KEY),
    _spec("RegSetValue", f"{_KEY}\\\u00fcber"),
    _spec("RegQueryValue", f"{_KEY}\\name"),
    _spec("RegEnumValue", _KEY),
    _spec("RegEnumKey", _KEY),
    _spec("RegSetInfoKey", _KEY),
    _spec("RegDeleteValue", f"{_KEY}\\name"),
    _spec("RegDeleteKey", _KEY),
    _spec("RegLoadKey", "HKLM\\work"),
    _spec("RegRenameKey", _KEY, EventDetail(new_path="renamed")),
    _spec("RegRenameKey", _KEY, EventDetail(new_path="\u03b1")),
    _spec("RegSetKeySecurity", _KEY),
    _spec("RegCloseKey", _KEY),
    *(EventSpec(operation="ReadFile", path=_FILE, result=result) for result in RESULT_CODES),
    EventSpec(operation="ReadFile", path=_FILE, result="0xC0009999", process=1, filetime=NEW_YEAR + 1_234_567),
)


class _LibraryOperation(Protocol):
    name: str


class _LibraryProcess(Protocol):
    pid: int
    parent_pid: int
    process_name: str
    image_path: str
    command_line: str
    user: str


class _LibraryEvent(Protocol):
    operation: _LibraryOperation
    path: str
    result: int
    details: dict[str, object]
    date_filetime: int
    process: _LibraryProcess


class _Library(Protocol):
    """The part of procmon-parser the tests use; the package ships no types."""

    def ProcmonLogsReader(self, stream: BinaryIO) -> Iterator[_LibraryEvent]: ...  # noqa: N802 - the library's name


class _LibraryConstants(Protocol):
    def get_error_message(self, code: int) -> str: ...


_library = cast("_Library", importlib.import_module("procmon_parser"))
_constants = cast("_LibraryConstants", importlib.import_module("procmon_parser.consts"))


def _write(path: Path, events: Sequence[EventSpec]) -> Path:
    return write_pml(path, processes=(APP, SYSTEM), events=events)


def _items(path: Path) -> list[ProcessSeen | LogEvent]:
    with closing(open_pml(path)) as log:
        return list(log.items())


def _events(path: Path) -> list[LogEvent]:
    return [item for item in _items(path) if isinstance(item, LogEvent)]


def _damaged_and_events(path: Path) -> tuple[int, int, list[LogEvent]]:
    """Read *path* and return the count of damaged events, of all events, and the events read."""
    with closing(open_pml(path)) as log:
        events = [item for item in log.items() if isinstance(item, LogEvent)]
        return log.damaged, log.read, events


def test_each_event_reads_as_it_was_recorded(tmp_path: Path) -> None:
    events = _events(_write(tmp_path / "log.pml", _RECORDING))

    assert [(event.operation, event.path, event.result, event.detail) for event in events] == [
        (spec.operation, spec.path, spec.result, spec.detail) for spec in _RECORDING
    ]


def test_the_library_reads_the_same_events(tmp_path: Path) -> None:
    path = _write(tmp_path / "log.pml", _RECORDING)
    with path.open("rb") as stream:
        theirs = [
            (event.operation.name, event.path, _constants.get_error_message(event.result), event.process.process_name)
            for event in _library.ProcmonLogsReader(stream)
        ]

    names = {item.number: item.process.name for item in _items(path) if isinstance(item, ProcessSeen)}
    ours = [(event.operation, event.path, event.result, names[event.process]) for event in _events(path)]

    assert len(theirs) == len(_RECORDING)
    assert ours == theirs


_DETAIL_KEYS = {
    "OpenResult": "open_result",
    "PageProtection": "page_protection",
    "New Name": "new_path",
}


def test_the_library_reads_the_same_details(tmp_path: Path) -> None:
    path = _write(tmp_path / "log.pml", _RECORDING)
    ours = _events(path)
    compared = 0
    with path.open("rb") as stream:
        for event, theirs in zip(ours, _library.ProcmonLogsReader(stream), strict=True):
            for key, name in _DETAIL_KEYS.items():
                if key in theirs.details:
                    assert getattr(event.detail, name) == theirs.details[key]
                    compared += 1
            details = {key: str(value) for key, value in theirs.details.items()}
            assert ("Delete On Close" in details.get("Options", "")) is event.detail.delete_on_close
            assert ("Paging I/O" in details.get("I/O Flags", "")) is event.detail.paging
            assert (details.get("Disposition") == "REG_CREATED_NEW_KEY") is event.detail.key_created
            if event.operation == "SetDispositionInformationFile":
                assert details["Delete"] == str(event.detail.delete)

    assert compared == 6 + 7 + 2


def test_both_paging_flags_mark_a_paging_write(tmp_path: Path) -> None:
    def details(flags: int) -> bytes:
        fixed = bytearray(60)
        struct.pack_into("<I", fixed, 4, flags)
        return bytes(4) + bytes(fixed) + struct.pack("<HH", 0x8001, 0) + b"C"

    specs = [EventSpec(operation="WriteFile", details=details(flags)) for flags in (0x2, 0x40, 0x42, 0x1, 0x20000)]

    paging = [event.detail.paging for event in _events(_write(tmp_path / "log.pml", specs))]

    assert paging == [True, True, True, False, False]


def test_a_name_ends_at_its_closing_nul(tmp_path: Path) -> None:
    renamed = _spec("SetRenameInformationFile", detail=EventDetail(new_path=f"{_OTHER}\0rest"))

    (event,) = _events(_write(tmp_path / "log.pml", [renamed]))

    assert event.detail.new_path == _OTHER


def test_a_name_that_is_no_valid_utf16_keeps_its_characters(tmp_path: Path) -> None:
    lone = "C:\\work\\\ud800.txt"

    (event,) = _events(_write(tmp_path / "log.pml", [_spec("WriteFile", lone)]))

    assert event.path == lone


def test_an_operation_with_no_known_name_reads_as_process_monitor_writes_it(tmp_path: Path) -> None:
    specs = [
        EventSpec(operation="SetInformationFile", path=_FILE, numbers=(3, 26, 250)),
        EventSpec(operation="CloseFile", path=_FILE, numbers=(3, 999, 0)),
        EventSpec(operation="RegCloseKey", path=_KEY, numbers=(2, 999, 0)),
    ]

    events = _events(_write(tmp_path / "log.pml", specs))

    assert [(event.operation, event.path) for event in events] == [
        ("<Unknown>", _FILE),
        ("<Unknown>", _FILE),
        ("<Unknown>", _KEY),
    ]


def test_an_open_result_with_no_known_name_says_so(tmp_path: Path) -> None:
    spec = EventSpec(operation="CreateFile", path=_FILE, extra=struct.pack("<I", 99))

    (event,) = _events(_write(tmp_path / "log.pml", [spec]))

    assert event.detail.open_result == "<unknown>"


def test_the_time_is_utc_text_and_exact_nanoseconds(tmp_path: Path) -> None:
    specs = [EventSpec(operation="WriteFile", path=_FILE, filetime=NEW_YEAR + 1_234_567)]

    (event,) = _events(_write(tmp_path / "log.pml", specs))

    assert event.time == "2026-01-01T00:00:00.1234567Z"
    assert event.time_ns == 1_767_225_600_123_456_700


@pytest.mark.parametrize("filetime", [0, 2**64 - 1])
def test_an_event_whose_time_no_clock_shows_is_damaged(tmp_path: Path, filetime: int) -> None:
    specs = [EventSpec(operation="WriteFile", path=_FILE, filetime=filetime), _spec("CloseFile")]

    damaged, read, events = _damaged_and_events(_write(tmp_path / "log.pml", specs))

    assert (damaged, read, [event.operation for event in events]) == (1, 2, ["CloseFile"])


def test_each_process_comes_once_before_its_first_event(tmp_path: Path) -> None:
    order = (1, 0, 1, 0)
    specs = [EventSpec(operation="WriteFile", path=_FILE, process=number) for number in order]

    items = _items(_write(tmp_path / "log.pml", specs))

    assert [
        (type(item).__name__, item.number if isinstance(item, ProcessSeen) else item.process) for item in items
    ] == [
        ("ProcessSeen", 1),
        ("LogEvent", 1),
        ("ProcessSeen", 0),
        ("LogEvent", 0),
        ("LogEvent", 1),
        ("LogEvent", 0),
    ]
    assert [item.process for item in items if isinstance(item, ProcessSeen)] == [SYSTEM, APP]


def test_a_process_with_no_event_that_is_yielded_does_not_come(tmp_path: Path) -> None:
    specs = [EventSpec(operation="Thread Create", process=1), _spec("WriteFile")]

    items = _items(_write(tmp_path / "log.pml", specs))

    assert [item.process.name for item in items if isinstance(item, ProcessSeen)] == ["app.exe"]


def test_events_of_other_classes_are_only_counted(tmp_path: Path) -> None:
    specs = [EventSpec(operation="Thread Create"), _spec("WriteFile"), EventSpec(operation="", numbers=(5, 1, 0))]

    damaged, read, events = _damaged_and_events(_write(tmp_path / "log.pml", specs))

    assert (damaged, read, len(events)) == (0, 3, 1)


def test_the_header_gives_the_host_and_the_first_time(tmp_path: Path) -> None:
    path = write_pml(tmp_path / "log.pml", processes=(APP,), events=[_spec("WriteFile")], host="PC-ONE")

    with closing(open_pml(path)) as log:
        assert (log.host, log.first_time_ns, log.read, log.damaged) == ("PC-ONE", 1_767_225_600_000_000_000, 0, 0)


def test_a_host_name_as_long_as_its_field_is_whole(tmp_path: Path) -> None:
    path = write_pml(tmp_path / "log.pml", processes=(APP,), events=[], host="PC-ONE-PC-ONE-16")

    with closing(open_pml(path)) as log:
        assert log.host == "PC-ONE-PC-ONE-16"


def test_a_log_without_events_or_host_says_so(tmp_path: Path) -> None:
    path = write_pml(tmp_path / "log.pml", processes=(APP,), events=[], host="")

    with closing(open_pml(path)) as log:
        assert (log.host, log.first_time_ns, list(log.items()), log.read) == (None, None, [], 0)


def test_the_first_time_is_of_the_first_event_that_has_one(tmp_path: Path) -> None:
    specs = [EventSpec(operation="WriteFile", path=_FILE, filetime=0), _spec("WriteFile")]

    with closing(open_pml(_write(tmp_path / "log.pml", specs))) as log:
        assert log.first_time_ns == 1_767_225_600_000_000_000


def test_the_items_can_be_read_twice(tmp_path: Path) -> None:
    with closing(open_pml(_write(tmp_path / "log.pml", _RECORDING))) as log:
        first = list(log.items())
        second = list(log.items())

        assert second == first
        assert log.read == len(_RECORDING)


def test_more_events_than_one_read_of_the_offsets_come_in_order(tmp_path: Path) -> None:
    count = 14_000
    specs = [EventSpec(operation="CloseFile", path=str(number)) for number in range(count)]

    events = _events(_write(tmp_path / "log.pml", specs))

    assert [event.path for event in events] == [str(number) for number in range(count)]


def test_a_closed_log_releases_its_file(tmp_path: Path) -> None:
    path = _write(tmp_path / "log.pml", _RECORDING)
    log = open_pml(path)

    log.close()
    log.close()

    path.unlink()
    with pytest.raises(ValueError, match="closed"):
        list(log.items())


#: What is written wrongly, and what the message must say.
_REFUSALS: tuple[tuple[Damage, str], ...] = (
    ({"signature": b"PMC_"}, "not a Process Monitor log"),
    ({"version": 8}, "current Process Monitor"),
    ({"version": 10}, "CSV"),
    ({"is_64bit": 0}, "32-bit"),
    ({"events_at": 0}, "not closed cleanly"),
    ({"offsets_at": 0}, "not closed cleanly"),
    ({"processes_at": 0}, "not closed cleanly"),
    ({"strings_at": 0}, "not closed cleanly"),
    ({"icons_at": 0}, "not closed cleanly"),
    ({"hosts_at": 0}, "not closed cleanly"),
    ({"header_size": 0x3A0}, "not closed cleanly"),
    ({"events_at": 2**63}, "outside the file"),
    ({"offsets_at": 2**63}, "outside the file"),
    ({"processes_at": 2**63}, "outside the file"),
    ({"strings_at": 2**64 - 1}, "outside the file"),
    ({"event_count": 0xFFFFFFFF}, "more events"),
    ({"string_count": 0xFFFFFFFF}, "more texts"),
    ({"process_count": 0xFFFFFFFF}, "more processes"),
    ({"process_at": 0xFFFFFFFF}, "outside the file"),
    ({"string_at": 0xFFFFFFFF}, "outside the file"),
)


def _is_open_here(path: Path) -> bool:
    """Whether this process holds *path* open; only Linux tells, and Windows refuses to delete such a file."""
    if sys.platform != "linux":
        return False
    return any(os.path.realpath(entry) == str(path) for entry in Path("/proc/self/fd").iterdir())


@pytest.mark.parametrize(("damage", "message"), _REFUSALS, ids=[str(next(iter(damage))) for damage, _ in _REFUSALS])
def test_a_log_that_cannot_be_read_is_refused_and_its_file_released(
    tmp_path: Path, damage: Damage, message: str
) -> None:
    path = write_pml(tmp_path / "log.pml", processes=(APP, SYSTEM), events=_RECORDING, **damage)

    with pytest.raises(LogFormatError) as caught:
        open_pml(path)

    assert str(caught.value).startswith(f"{path}: ")
    assert message in str(caught.value)
    assert not _is_open_here(path)
    path.unlink()


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        ({"string_size": 0x7FFFFFFF}, "longer than"),
        ({"string_size": 128 * 1024 + 2}, "longer than"),
        ({"string_size": 0xFFFE}, "outside the file"),
        ({"string_size": 3}, "UTF-16"),
        ({"string_number": 0xFFFFFFFF}, "text that is not there"),
    ],
    ids=["huge", "over-the-limit", "past-the-end", "odd", "number"],
)
def test_a_damaged_text_of_a_process_ends_the_run(tmp_path: Path, damage: Damage, message: str) -> None:
    path = write_pml(tmp_path / "log.pml", processes=(APP,), events=_RECORDING, **damage)

    with closing(open_pml(path)) as log, pytest.raises(LogFormatError) as caught:
        list(log.items())

    assert str(caught.value).startswith(f"{path}: ")
    assert message in str(caught.value)


def test_a_text_as_long_as_the_limit_is_read(tmp_path: Path) -> None:
    command_line = "x" * (64 * 1024 - 1)
    process = LogProcess(name="app.exe", pid=100, parent_pid=4, command_line=command_line)
    path = write_pml(tmp_path / "log.pml", processes=(process,), events=[_spec("WriteFile")])

    assert _items(path)[0] == ProcessSeen(0, process)


@pytest.mark.parametrize("size", [0, 3, 4, 0x234, _HEADER_SIZE - 1])
def test_a_file_shorter_than_a_header_is_refused(tmp_path: Path, size: int) -> None:
    whole = _write(tmp_path / "log.pml", _RECORDING).read_bytes()
    path = tmp_path / "short.pml"
    path.write_bytes(whole[:size])

    with pytest.raises(LogFormatError, match="not a Process Monitor log" if size < 4 else "not closed cleanly"):
        open_pml(path)


def test_a_log_over_four_gibibytes_is_refused_and_one_of_that_size_is_not(tmp_path: Path) -> None:
    header = _write(tmp_path / "log.pml", _RECORDING).read_bytes()[:_HEADER_SIZE]

    assert parse_header(header, size=2**32) is not None
    with pytest.raises(DamageError, match="split the recording"):
        parse_header(header, size=2**32 + 1)


def test_nothing_of_a_log_lies_inside_its_header() -> None:
    check_inside(_HEADER_SIZE, 1, size=2000, what="a text")
    with pytest.raises(DamageError, match="a text lies outside the file"):
        check_inside(_HEADER_SIZE - 1, 1, size=2000, what="a text")


def test_the_count_of_processes_and_the_size_of_details_have_a_limit_of_their_own() -> None:
    size = 2**32
    head = bytearray(event_bytes(EventSpec(operation="WriteFile", path=_FILE))[:52])

    check_processes(1_000_000, at=_HEADER_SIZE, size=size)
    with pytest.raises(DamageError, match="more processes"):
        check_processes(1_000_001, at=_HEADER_SIZE, size=size)
    struct.pack_into("<I", head, 0x2C, 16 * 1024 * 1024)
    assert parse_event_head(bytes(head), at=_HEADER_SIZE, size=size).operation == 24
    struct.pack_into("<I", head, 0x2C, 16 * 1024 * 1024 + 1)
    with pytest.raises(DamageError, match="too long"):
        parse_event_head(bytes(head), at=_HEADER_SIZE, size=size)


_DAMAGED_EVENTS: dict[str, EventSpec] = {
    "unknown process": EventSpec(operation="WriteFile", path=_FILE, process=99),
    "details past the end": EventSpec(operation="WriteFile", path=_FILE, details_size=0x00FF_FFFF),
    "details over the limit": EventSpec(operation="WriteFile", path=_FILE, details_size=0xFFFF_FFFF),
    "no details": EventSpec(operation="WriteFile", details=b""),
    "no registry details": EventSpec(operation="RegSetValue", details=b""),
    "a path longer than its details": EventSpec(
        operation="WriteFile", details=bytes(64) + struct.pack("<HH", 0x8000 | 100, 0) + b"C:"
    ),
    "a wide path longer than its details": EventSpec(
        operation="WriteFile", details=bytes(64) + struct.pack("<HH", 2, 0) + b"C\0"
    ),
    "a path of one byte per character that is not ASCII": EventSpec(
        operation="WriteFile", details=bytes(64) + struct.pack("<HH", 0x8000 | 1, 0) + b"\xe4"
    ),
    "a registry path longer than its details": EventSpec(operation="RegDeleteKey", details=b"\xff\xff"),
    "a rename without its name": EventSpec(
        operation="SetRenameInformationFile",
        details=bytes((10, 0, 0, 0)) + bytes(64) + bytes(16) + struct.pack("<I", 0x7FFFFFFF) + b"C\0",
    ),
    "a rename of half a character": EventSpec(
        operation="SetRenameInformationFile",
        details=bytes((10, 0, 0, 0)) + bytes(64) + bytes(16) + struct.pack("<I", 3) + b"C\0D",
    ),
    "a disposition without its flag": EventSpec(
        operation="SetDispositionInformationFile", details=bytes((13, 0, 0, 0)) + bytes(64)
    ),
    "an extra block past the end": EventSpec(operation="CreateFile", path=_FILE, extra_offset=0xFFFF_FFF0),
    "an extra block inside the event": EventSpec(operation="CreateFile", path=_FILE, extra_offset=60),
    "an empty extra block": EventSpec(operation="RegCreateKey", path=_KEY, extra=b"\0"),
}


@pytest.mark.parametrize("spec", _DAMAGED_EVENTS.values(), ids=_DAMAGED_EVENTS)
def test_a_damaged_event_is_counted_and_the_next_one_read(tmp_path: Path, spec: EventSpec) -> None:
    path = _write(tmp_path / "log.pml", [spec, _spec("CloseFile")])

    damaged, read, events = _damaged_and_events(path)

    assert (damaged, read, [event.operation for event in events]) == (1, 2, ["CloseFile"])


@pytest.mark.parametrize("offset", [0xFFFF_FFFF, 2**31])
def test_an_event_past_the_end_is_counted(tmp_path: Path, offset: int) -> None:
    path = write_pml(
        tmp_path / "log.pml", processes=(APP,), events=[_spec("WriteFile"), _spec("CloseFile")], event_at=offset
    )

    damaged, read, events = _damaged_and_events(path)

    assert (damaged, read, [event.operation for event in events]) == (1, 2, ["WriteFile"])


def test_details_beyond_every_name_are_not_held(tmp_path: Path) -> None:
    spec = _spec("RegSetValue", _KEY)
    plain = event_bytes(spec)
    details = plain[52:] + bytes(15 * 1024 * 1024)
    path = _write(tmp_path / "log.pml", [EventSpec(operation="RegSetValue", details=details)])

    peak, (damaged, _, events) = _peak(path)

    assert (damaged, [event.path for event in events]) == (0, [_KEY])
    assert peak < _PEAK_LIMIT


def _peak(path: Path) -> tuple[int, tuple[int, int, list[LogEvent]]]:
    """Read *path*, once to warm the code and once measured."""

    def run() -> tuple[int, int, list[LogEvent]]:
        try:
            return _damaged_and_events(path)
        except LogFormatError:
            return -1, 0, []

    run()
    tracemalloc.start()
    try:
        result = run()
        return tracemalloc.get_traced_memory()[1], result
    finally:
        tracemalloc.stop()


_HOSTILE: tuple[Damage, ...] = (
    {"event_count": 0xFFFFFFFF},
    {"string_count": 0xFFFFFFFF},
    {"string_size": 0x7FFFFFFF},
    {"process_count": 0xFFFFFFFF},
    {"offsets_at": 0xFFFFFFFF},
    {"event_at": 0xFFFFFFFF},
)


@pytest.mark.parametrize("damage", _HOSTILE, ids=[str(next(iter(damage))) for damage in _HOSTILE])
def test_a_hostile_number_makes_the_reader_hold_nothing(tmp_path: Path, damage: Damage) -> None:
    path = write_pml(tmp_path / "log.pml", processes=(APP,), events=_RECORDING, **damage)

    peak, (damaged, _, _) = _peak(path)

    assert damaged != 0
    assert peak < _PEAK_LIMIT


def _stream_peak(path: Path) -> int:
    def run() -> int:
        with closing(open_pml(path)) as log:
            return sum(1 for _ in log.items())

    run()
    tracemalloc.start()
    try:
        run()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_the_memory_does_not_grow_with_the_events(tmp_path: Path) -> None:
    peaks = [
        _stream_peak(_write(tmp_path / f"{count}.pml", [_spec("WriteFile", stack=4)] * count))
        for count in (14_000, 28_000)
    ]

    assert peaks[1] < peaks[0] * 1.2


def test_a_log_that_shrinks_while_it_is_read_ends_the_run(tmp_path: Path) -> None:
    path = _write(tmp_path / "log.pml", [_spec("WriteFile", stack=20)] * 20_000)

    with closing(open_pml(path)) as log:
        items = log.items()
        next(items)
        os.truncate(path, 200_000)
        with pytest.raises(LogFormatError, match="changed while"):
            list(items)


def test_a_file_that_is_not_there_is_an_access_error(tmp_path: Path) -> None:
    path = tmp_path / "missing.pml"

    with pytest.raises(StoreAccessError) as caught:
        open_pml(path)

    assert str(caught.value).startswith(f"{path}: cannot read the log: ")
    assert isinstance(caught.value.__cause__, FileNotFoundError)


@pytest.mark.os_linux
def test_a_file_that_cannot_be_read_is_an_access_error() -> None:
    with pytest.raises(StoreAccessError, match="cannot read the log") as caught:
        open_pml(Path("/proc/self/mem"))

    assert isinstance(caught.value.__cause__, OSError)


def test_a_directory_is_an_access_error(tmp_path: Path) -> None:
    with pytest.raises(StoreAccessError, match="not a regular file"):
        open_pml(tmp_path)


@pytest.mark.os_posix
def test_a_named_pipe_is_refused_without_waiting_for_a_writer(tmp_path: Path) -> None:
    if sys.platform == "win32":  # narrows os.mkfifo for the type checker; the marker skips it there
        pytest.skip("Windows has no os.mkfifo")
    path = tmp_path / "log.pml"
    os.mkfifo(path)

    with pytest.raises(StoreAccessError, match="not a regular file"):
        open_pml(path)


def test_the_writer_writes_the_same_recording_as_csv(tmp_path: Path) -> None:
    columns = ("Process Name", "Operation", "Path", "Result", "Detail")
    renamed = EventSpec(operation="SetRenameInformationFile", path=_FILE, detail=EventDetail(new_path=_OTHER))

    path = write_csv_log(tmp_path / "log.csv", processes=(APP,), events=[renamed], columns=columns)

    assert path.read_bytes().decode("utf-8-sig").split("\r\n") == [
        '"Process Name","Operation","Path","Result","Detail"',
        f'"app.exe","SetRenameInformationFile","{_FILE}","SUCCESS","ReplaceIfExists: False, FileName: {_OTHER}"',
        "",
    ]
