r"""The reader of Process Monitor's CSV logs, on made-up logs."""

from __future__ import annotations

import csv
import io
import os
import sys
import tracemalloc
from contextlib import closing
from typing import TYPE_CHECKING, Final

import pytest
from open_files import is_open_here
from pml_writer import APP, SYSTEM, EventSpec, write_csv_log, write_pml

from sysdelta.adapters.procmon.csv_log import open_csv
from sysdelta.adapters.procmon.pml import open_pml
from sysdelta.domain.errors import LogFormatError, StoreAccessError
from sysdelta.domain.procmon import EventDetail, LogEvent, LogProcess, ProcessSeen

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

    from sysdelta.application.ports import LogSource

pytestmark = pytest.mark.os_agnostic

_FILE: Final = "C:\\work\\a.txt"
_OTHER: Final = "C:\\work\\a, b.txt"
_KEY: Final = "HKLM\\SOFTWARE\\work"
_DEFAULT: Final = ("Time of Day", "Process Name", "PID", "Operation", "Path", "Result", "Detail")
_ALL: Final = (*_DEFAULT, "User", "Command Line", "Image Path")
_REQUIRED: Final = ("Process Name", "Operation", "Path", "Result", "Detail")
_ROW: Final = ("app.exe", "WriteFile", _FILE, "SUCCESS", "Offset: 0, Length: 3, Priority: Normal")
_MIB: Final = 1024 * 1024


def _spec(operation: str, path: str = _FILE, detail: EventDetail | None = None) -> EventSpec:
    return EventSpec(operation=operation, path=path, detail=detail or EventDetail())


#: Every operation whose details decide something, both ways, and events of other classes between them.
_RECORDING: Final = (
    _spec("CreateFile", detail=EventDetail(open_result="Created")),
    _spec("CreateFile", "C:\\work\\\u03b1\u4e2d\U0001f600.txt", EventDetail(open_result="Opened")),
    _spec("CreateFile", detail=EventDetail(open_result="Superseded", delete_on_close=True)),
    EventSpec(operation="CreateFile", path=_FILE, result="NAME NOT FOUND"),
    EventSpec(operation="Thread Create", process=1),
    _spec("WriteFile", detail=EventDetail(paging=True)),
    EventSpec(operation="WriteFile", path=_FILE, process=1),
    _spec("ReadFile", detail=EventDetail(paging=True)),
    _spec("CreateFileMapping", detail=EventDetail(page_protection="PAGE_READWRITE|PAGE_NOCACHE")),
    EventSpec(
        operation="CreateFileMapping",
        path=_FILE,
        result="FILE LOCKED WITH WRITERS",
        detail=EventDetail(page_protection="PAGE_EXECUTE_READWRITE"),
    ),
    _spec("CreateFileMapping"),
    _spec("FileSystemControl", detail=EventDetail(control="FSCTL_SET_ZERO_DATA")),
    _spec("FileSystemControl", detail=EventDetail(control="0x900a8")),
    _spec("SetRenameInformationFile", detail=EventDetail(new_path=_OTHER)),
    _spec("SetRenameInformationEx", detail=EventDetail(new_path=_OTHER)),
    _spec("SetRenameInformationExBypassAccessCheck", detail=EventDetail(new_path=_OTHER)),
    _spec("SetLinkInformationFile", detail=EventDetail(new_path=f"\\??\\{_OTHER}")),
    _spec("SetDispositionInformationFile", detail=EventDetail(delete=True)),
    _spec("SetDispositionInformationFile", detail=EventDetail(delete=False)),
    _spec("SetDispositionInformationEx", detail=EventDetail(delete=True)),
    _spec("SetDispositionInformationEx", detail=EventDetail(delete=False)),
    _spec("SetEndOfFileInformationFile"),
    _spec("CloseFile", ""),
    _spec("RegCreateKey", _KEY, EventDetail(key_created=True)),
    _spec("RegCreateKey", _KEY),
    _spec("RegSetValue", f"{_KEY}\\a\\b, c"),
    _spec("RegRenameKey", _KEY, EventDetail(new_path="new, name")),
)


def _text(rows: Iterable[Sequence[str]], *, header: Sequence[str] = _REQUIRED) -> str:
    out = io.StringIO(newline="")
    csv.writer(out, quoting=csv.QUOTE_ALL).writerows([header, *rows])
    return out.getvalue()


def _write(path: Path, *rows: Sequence[str], header: Sequence[str] = _REQUIRED) -> Path:
    path.write_bytes(_text(rows, header=header).encode())
    return path


def _items(path: Path) -> list[ProcessSeen | LogEvent]:
    with closing(open_csv(path)) as log:
        return list(log.items())


def _events(path: Path) -> list[LogEvent]:
    return [item for item in _items(path) if isinstance(item, LogEvent)]


def _processes(path: Path) -> list[ProcessSeen]:
    return [item for item in _items(path) if isinstance(item, ProcessSeen)]


def _refusal(path: Path) -> str:
    """Open and read *path*, which must be refused and released, and return the message without the file's name."""
    with pytest.raises(LogFormatError) as caught, closing(open_csv(path)) as log:
        list(log.items())
    assert not is_open_here(path)
    path.unlink()
    name, _, reason = str(caught.value).partition(f"{path}: ")
    assert name == ""
    return reason


def _facts(log: LogSource) -> tuple[int, list[tuple[object, ...]]]:
    """What both formats say about a recording: the number of events, and all but the time of each one."""
    names: dict[int, str] = {}
    facts: list[tuple[object, ...]] = []
    with closing(log):
        for item in log.items():
            if isinstance(item, ProcessSeen):
                names[item.number] = item.process.name
            else:
                facts.append((item.operation, item.path, item.result, item.detail, names[item.process]))
        return log.read, facts


def test_a_csv_and_a_pml_of_one_recording_say_the_same(tmp_path: Path) -> None:
    processes = (APP, SYSTEM)
    in_csv = write_csv_log(tmp_path / "log.csv", processes=processes, events=_RECORDING, columns=_DEFAULT)
    in_pml = write_pml(tmp_path / "log.pml", processes=processes, events=_RECORDING)

    count, facts = _facts(open_csv(in_csv))

    assert (count, facts) == _facts(open_pml(in_pml))
    assert count == len(_RECORDING)
    assert len(facts) == len(_RECORDING) - 1


def test_a_log_without_a_byte_order_mark_reads_the_same(tmp_path: Path) -> None:
    marked = write_csv_log(tmp_path / "log.csv", processes=(APP, SYSTEM), events=_RECORDING, columns=_ALL)
    plain = tmp_path / "plain.csv"
    plain.write_bytes(marked.read_bytes().removeprefix(b"\xef\xbb\xbf"))

    items = _items(plain)

    assert plain.stat().st_size == marked.stat().st_size - 3
    assert items == _items(marked)
    assert items


_OPENED: Final = (
    "Desired Access: Generic Write, Delete, Disposition: Open, Options: {options}, Attributes: N, "
    "ShareMode: Read, Write, Delete, AllocationSize: 0, OpenResult: Opened"
)
_LINK_FLAGS: Final = "FILE_DISPOSITION_POSIX_SEMANTICS"


@pytest.mark.parametrize(
    ("operation", "text", "expected"),
    [
        (
            "CreateFile",
            _OPENED.format(options="Synchronous IO Non-Alert, Delete On Close"),
            EventDetail(open_result="Opened", delete_on_close=True),
        ),
        (
            "CreateFile",
            _OPENED.format(options="Delete On Close, Directory"),
            EventDetail(open_result="Opened", delete_on_close=True),
        ),
        ("CreateFile", _OPENED.format(options=""), EventDetail(open_result="Opened")),
        ("CreateFile", "Options: Directory, Impersonating: Delete On Close", EventDetail()),
        ("CreateFile", "Impersonating: a, OpenResult: Created", EventDetail(open_result="Created")),
        ("CreateFile", "OpenResult: Created, Impersonating: a", EventDetail(open_result="Created")),
        ("CreateFile", "NoOpenResult: Created", EventDetail()),
        ("CreateFile", "", EventDetail()),
        ("WriteFile", "Length: 4.096, I/O Flags: Non-cached, Paging I/O, Priority: Normal", EventDetail(paging=True)),
        (
            "WriteFile",
            "Offset: 0, I/O Flags: Non-cached, Synchronous Paging I/O, Priority: Normal",
            EventDetail(paging=True),
        ),
        ("WriteFile", "Offset: 0, I/O Flags: Synchronous Paging I/O", EventDetail(paging=True)),
        ("WriteFile", "Offset: 0, I/O Flags: Non-cached, Write Through, Priority: Normal", EventDetail()),
        ("WriteFile", "Offset: 0, Length: 1, Priority: Normal", EventDetail()),
        ("CreateFileMapping", "SyncType: SyncTypeOther", EventDetail()),
        (
            "CreateFileMapping",
            "SyncType: SyncTypeCreateSection, PageProtection: PAGE_READWRITE",
            EventDetail(page_protection="PAGE_READWRITE"),
        ),
        (
            "FileSystemControl",
            "Control: 0x98344 (Device:0x9 Function:209 Method: 0)",
            EventDetail(control="FSCTL_DUPLICATE_EXTENTS_TO_FILE"),
        ),
        ("FileSystemControl", "Control: 0x900C4", EventDetail(control="FSCTL_SET_SPARSE")),
        ("FileSystemControl", "Control: FSCTL_SET_SPARSE", EventDetail(control="FSCTL_SET_SPARSE")),
        ("FileSystemControl", f"Control: 0x{'9' * 5000}", EventDetail(control=f"0x{'9' * 5000}")),
        ("FileSystemControl", "", EventDetail()),
        ("SetDispositionInformationFile", "Delete: True", EventDetail(delete=True)),
        ("SetDispositionInformationFile", "Delete: False", EventDetail(delete=False)),
        ("SetDispositionInformationFile", "", EventDetail()),
        ("SetDispositionInformationEx", f"Flags: FILE_DISPOSITION_DELETE, {_LINK_FLAGS}", EventDetail(delete=True)),
        ("SetDispositionInformationEx", f"Flags: {_LINK_FLAGS}, FILE_DISPOSITION_DELETE", EventDetail(delete=True)),
        ("SetDispositionInformationEx", f"Flags: {_LINK_FLAGS}", EventDetail(delete=False)),
        ("SetDispositionInformationEx", "", EventDetail()),
        ("SetRenameInformationFile", f"ReplaceIfExists: True, FileName: {_OTHER}", EventDetail(new_path=_OTHER)),
        (
            "SetRenameInformationFile",
            "ReplaceIfExists: True, FileName: C:\\a, FileName: b",
            EventDetail(new_path="C:\\a, FileName: b"),
        ),
        (
            "SetLinkInformationFile",
            f"ReplaceIfExists: False, FileName: \\??\\{_OTHER}",
            EventDetail(new_path=f"\\??\\{_OTHER}"),
        ),
        ("RegRenameKey", "New Name: a, b", EventDetail(new_path="a, b")),
        ("RegRenameKey", "", EventDetail()),
        (
            "RegCreateKey",
            "Desired Access: Read, Granted Access: None 0x0, Disposition: REG_CREATED_NEW_KEY",
            EventDetail(key_created=True),
        ),
        ("RegCreateKey", "Desired Access: Read, Disposition: REG_OPENED_EXISTING_KEY", EventDetail()),
        ("RegCreateKey", "Desired Access: Read", EventDetail()),
        # Names of files stand in the details of other operations; what they hold decides nothing.
        ("QueryDirectory", "Filter: a, Delete: True, FileName: b, OpenResult: Created", EventDetail()),
    ],
)
def test_the_details_that_decide_a_change_are_read(
    tmp_path: Path, operation: str, text: str, expected: EventDetail
) -> None:
    path = _write(tmp_path / "log.csv", ("app.exe", operation, _FILE, "SUCCESS", text))

    (event,) = _events(path)

    assert event.detail == expected


def test_a_time_is_kept_as_the_log_words_it(tmp_path: Path) -> None:
    path = _write(tmp_path / "log.csv", ("8:06:22,1234567 PM", *_ROW), header=("Time of Day", *_REQUIRED))

    (event,) = _events(path)

    assert (event.time, event.time_ns) == ("8:06:22,1234567 PM", None)


def test_the_column_with_the_date_wins(tmp_path: Path) -> None:
    header = ("Time of Day", "Date & Time", *_REQUIRED)
    path = _write(tmp_path / "log.csv", ("8:06:22 PM", "1/1/2026 8:06:22 PM", *_ROW), header=header)

    (event,) = _events(path)

    assert event.time == "1/1/2026 8:06:22 PM"


def test_a_log_with_only_the_needed_columns_is_read(tmp_path: Path) -> None:
    path = _write(tmp_path / "log.csv", _ROW)

    with closing(open_csv(path)) as log:
        assert (log.host, log.first_time_ns, log.read, log.damaged) == (None, None, 0, 0)
        assert list(log.items()) == [
            ProcessSeen(0, LogProcess(name="app.exe", pid=None)),
            LogEvent(
                process=0,
                operation="WriteFile",
                path=_FILE,
                result="SUCCESS",
                detail=EventDetail(),
                time="",
                time_ns=None,
            ),
        ]
        assert (log.read, log.damaged) == (1, 0)


def test_the_columns_are_found_by_name_in_any_order(tmp_path: Path) -> None:
    columns = ("Image Path", "Detail", "User", "Result", "Command Line", "Path", "PID", "Operation", "Process Name")
    path = write_csv_log(tmp_path / "log.csv", processes=(APP,), events=[_spec("CloseFile")], columns=columns)

    seen, event = _items(path)

    assert seen == ProcessSeen(
        0,
        LogProcess(name=APP.name, pid=APP.pid, image_path=APP.image_path, user=APP.user, command_line=APP.command_line),
    )
    assert isinstance(event, LogEvent)
    assert (event.operation, event.path, event.result) == ("CloseFile", _FILE, "SUCCESS")


@pytest.mark.parametrize(
    ("text", "pid"),
    [
        ("0", 0),
        ("4", 4),
        ("4294967295", 4294967295),
        ("", None),
        ("1.234", None),
        ("-4", None),
        ("4 ", None),
        ("4\n", None),
        ("\u0664", None),
        ("\u00b2", None),
        ("12345678901", None),
        ("9" * 5000, None),
    ],
)
def test_only_plain_digits_are_a_process_id(tmp_path: Path, text: str, pid: int | None) -> None:
    path = _write(tmp_path / "log.csv", (text, *_ROW), header=("PID", *_REQUIRED))

    (seen,) = _processes(path)

    assert seen.process.pid == pid


def test_each_process_comes_once_before_its_first_event(tmp_path: Path) -> None:
    header = ("PID", "User", "Image Path", "Command Line", *_REQUIRED)
    first = ("1", "u", "i", "c")
    others = [("2", "u", "i", "c"), ("1", "v", "i", "c"), ("1", "u", "j", "c"), ("1", "u", "i", "d")]
    identities = [first, *others, first]
    path = _write(tmp_path / "log.csv", *((*identity, *_ROW) for identity in identities), header=header)

    items = _items(path)

    numbers = [("seen", item.number) if isinstance(item, ProcessSeen) else ("event", item.process) for item in items]
    pairs = [(kind, number) for number in range(5) for kind in ("seen", "event")]
    assert numbers == [*pairs, ("event", 0)]


def test_neighbouring_columns_of_two_processes_are_not_run_together(tmp_path: Path) -> None:
    header = ("User", "Image Path", *_REQUIRED)
    path = _write(tmp_path / "log.csv", ("ab", "c", *_ROW), ("a", "bc", *_ROW), header=header)

    assert len(_processes(path)) == 2


def test_the_items_can_be_read_twice(tmp_path: Path) -> None:
    path = write_csv_log(tmp_path / "log.csv", processes=(APP, SYSTEM), events=_RECORDING, columns=_ALL)

    with closing(open_csv(path)) as log:
        first = list(log.items())
        again = list(log.items())
        assert log.read == len(_RECORDING)

    assert first == again


def test_events_of_other_classes_are_only_counted(tmp_path: Path) -> None:
    others = ("Process Start", "Thread Exit", "Load Image", "TCP Send", "UDP Receive", "Process Profiling")
    path = _write(tmp_path / "log.csv", *(("app.exe", name, _FILE, "SUCCESS", "") for name in others))

    with closing(open_csv(path)) as log:
        assert list(log.items()) == []
        assert log.read == len(others)


@pytest.mark.parametrize("operation", ["<Unknown>", "NewOperation", "IRP_MJ_CLOSE"])
def test_an_operation_that_is_not_known_is_yielded(tmp_path: Path, operation: str) -> None:
    path = _write(tmp_path / "log.csv", ("app.exe", operation, _FILE, "SUCCESS", ""))

    assert [event.operation for event in _events(path)] == [operation]


def test_a_text_that_holds_line_breaks_and_quotes_is_one_text(tmp_path: Path) -> None:
    command = 'app.exe "a\r\nb"\n,c'
    path = _write(tmp_path / "log.csv", (command, *_ROW), header=("Command Line", *_REQUIRED))

    (seen,) = _processes(path)

    assert seen.process.command_line == command


@pytest.mark.parametrize("operation", ["IRP_MJ_CREATE", "IRP_MJ_WRITE", "IRP_MJ_SET_INFORMATION"])
def test_a_log_saved_with_advanced_output_is_refused(tmp_path: Path, operation: str) -> None:
    path = _write(tmp_path / "log.csv", _ROW, ("app.exe", operation, _FILE, "SUCCESS", ""))

    assert _refusal(path) == (
        "saved with Advanced Output; switch it off in Process Monitor (Filter menu) and save again"
    )


_ADVICE: Final = "save the log with the default columns, in English"


@pytest.mark.parametrize(
    ("header", "missing"),
    [
        (_REQUIRED[:-1], "Detail"),
        (("Tageszeit", "Prozessname", "PID", "Vorgang", "Pfad", "Ergebnis", "Detail"), "Process Name, Operation, Path"),
        (("process name", *_REQUIRED[1:]), "Process Name"),
    ],
    ids=["no-detail", "german", "other-case"],
)
def test_a_missing_column_is_named(tmp_path: Path, header: Sequence[str], missing: str) -> None:
    reason = _refusal(_write(tmp_path / "log.csv", header=header))

    assert missing in reason
    assert _ADVICE in reason


@pytest.mark.parametrize("data", [b"", b"\xef\xbb\xbf", b"\r\n", b"no log at all"])
def test_a_file_without_the_columns_is_refused_when_it_is_opened(tmp_path: Path, data: bytes) -> None:
    path = tmp_path / "log.csv"
    path.write_bytes(data)

    with pytest.raises(LogFormatError) as caught:
        open_csv(path)

    assert ", ".join(_REQUIRED) in str(caught.value)
    assert _ADVICE in str(caught.value)
    assert not is_open_here(path)
    path.unlink()


_GOOD: Final = _text([_ROW]).encode()


@pytest.mark.parametrize(
    ("data", "line", "reason"),
    [
        (_GOOD + b'"app.exe","WriteFile"\r\n', 3, "2 fields instead of 5"),
        (_GOOD + b'"a","b","c","d","e","f"\r\n', 3, "6 fields instead of 5"),
        (_GOOD + b"\r\n" + _GOOD, 3, "0 fields instead of 5"),
        (_GOOD + b'"app.exe","Wr', 3, "not valid CSV"),
        (_GOOD + b'"app.exe,"WriteFile","","",""\r\n' + _GOOD, 3, "not valid CSV"),
        (_GOOD + b'"app.exe","a"b"\r\n', 3, "not valid CSV"),
        (_GOOD + b"a\rb\r\n", 3, "not valid CSV"),
        (_GOOD + b'"a\r\nb\r\nc","WriteFile"\r\n', 3, "2 fields instead of 5"),
        (_GOOD + b'"a\r\nb","WriteFile","","",""\r\n"a"\r\n', 5, "1 fields instead of 5"),
        (_GOOD + b'"app.exe","\xff","","",""\r\n', 3, "not UTF-8"),
        (_text([_ROW] * 500).encode() + b"\xed\xa0\x80\r\n", 502, "not UTF-8"),
        ("\ufeff".encode("utf-16-le") + b"P\0r\0", 1, "not UTF-8"),
        (_GOOD + b'"' + b"a" * 200_000 + b'","WriteFile","","",""\r\n', 3, "not valid CSV"),
    ],
    ids=[
        "too-few-fields",
        "too-many-fields",
        "empty-line",
        "cut-off",
        "quote-not-closed",
        "text-after-quote",
        "bare-carriage-return",
        "begins-lines-before",
        "after-a-text-of-two-lines",
        "bad-byte",
        "bad-byte-far-in",
        "utf-16",
        "huge-field",
    ],
)
def test_a_damaged_row_ends_the_run_and_names_its_line(tmp_path: Path, data: bytes, line: int, reason: str) -> None:
    path = tmp_path / "log.csv"
    path.write_bytes(data)

    message = _refusal(path)

    assert message.startswith(f"line {line}: ")
    assert reason in message


def test_the_rows_before_a_damaged_one_are_yielded(tmp_path: Path) -> None:
    path = tmp_path / "log.csv"
    path.write_bytes(_GOOD + b"\xff\r\n")

    with closing(open_csv(path)) as log:
        items = log.items()
        assert isinstance(next(items), ProcessSeen)
        assert isinstance(next(items), LogEvent)
        with pytest.raises(LogFormatError):
            next(items)


def _read_all(path: Path) -> tuple[int, int, str]:
    """Return the most memory reading *path* held, the number of items and the refusal, if any."""
    count, reason = 0, ""
    tracemalloc.start()
    try:
        with closing(open_csv(path)) as log:
            for _ in log.items():
                count += 1
    except LogFormatError as exc:
        reason = str(exc)
    finally:
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
    return peak, count, reason


@pytest.mark.parametrize(
    ("data", "line"),
    [
        (b'"' + b"a" * (2 * _MIB), 1),
        (_GOOD + b"a" * (2 * _MIB) + b"\r\n", 3),
        # No line is long, but the quote at the end of each one keeps the row open.
        (_GOOD + b'"a\r\n' + b'b","c\r\n' * 400_000, 3),
    ],
    ids=["header", "row", "row-of-many-lines"],
)
def test_a_row_longer_than_the_limit_is_refused(tmp_path: Path, data: bytes, line: int) -> None:
    path = tmp_path / "log.csv"
    path.write_bytes(data)

    peak, _, reason = _read_all(path)

    assert reason.startswith(f"{path}: line {line}: longer than")
    assert peak < 32 * _MIB


def test_a_row_as_long_as_the_limit_is_read(tmp_path: Path) -> None:
    # Eleven texts, since none may be longer than 131,072 characters.
    header = (*_REQUIRED, *(f"Column {number}" for number in range(11)))
    fill = ["a" * 95_000] * 11
    size = len(_text([(*_ROW, *fill)], header=header)) - len(_text([], header=header))
    fill[-1] += "a" * (_MIB - size)
    exact = _write(tmp_path / "exact.csv", (*_ROW, *fill), header=header)
    fill[-1] += "a"
    longer = _write(tmp_path / "longer.csv", (*_ROW, *fill), header=header)

    assert len(_events(exact)) == 1
    assert "longer than" in _refusal(longer)


def test_the_number_of_processes_has_a_limit(tmp_path: Path) -> None:
    rows = [(str(number), *_ROW) for number in range(100_001)]
    path = _write(tmp_path / "log.csv", *rows, header=("PID", *_REQUIRED))

    _, count, reason = _read_all(path)

    assert count == 200_000
    assert "more than 100,000 processes" in reason


def test_the_texts_of_the_processes_are_not_held(tmp_path: Path) -> None:
    rows = [(f"{number} {'a' * 60_000}", *_ROW) for number in range(200)]
    path = _write(tmp_path / "log.csv", *rows, header=("Command Line", *_REQUIRED))

    peak, count, _ = _read_all(path)

    assert count == 400
    assert peak < 2 * _MIB


def test_the_memory_does_not_grow_with_the_events(tmp_path: Path) -> None:
    small = _write(tmp_path / "small.csv", *[_ROW] * 2_000)
    large = _write(tmp_path / "large.csv", *[_ROW] * 16_000)
    _read_all(small)  # what is made once, at the first use

    peaks = [_read_all(path)[0] for path in (small, large)]

    assert peaks[1] < peaks[0] * 1.2


def test_a_closed_log_releases_its_file(tmp_path: Path) -> None:
    path = _write(tmp_path / "log.csv", _ROW)
    log = open_csv(path)

    log.close()
    log.close()

    assert not is_open_here(path)
    path.unlink()
    with pytest.raises(ValueError, match="closed"):
        list(log.items())


def test_a_file_that_is_not_there_is_an_access_error(tmp_path: Path) -> None:
    with pytest.raises(StoreAccessError, match="cannot read the log"):
        open_csv(tmp_path / "missing.csv")


@pytest.mark.os_posix
def test_a_named_pipe_is_refused_without_waiting_for_a_writer(tmp_path: Path) -> None:
    if sys.platform == "win32":  # narrows os.mkfifo for the type checker; the marker skips it there
        pytest.skip("Windows has no os.mkfifo")
    path = tmp_path / "log.csv"
    os.mkfifo(path)

    with pytest.raises(StoreAccessError, match="not a regular file"):
        open_csv(path)
