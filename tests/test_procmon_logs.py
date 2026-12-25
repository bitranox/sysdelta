"""Opening several Process Monitor logs of one recording."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest
from open_files import is_open_here
from pml_writer import APP, NEW_YEAR, EventSpec, write_csv_log, write_pml

from sysdelta.adapters.procmon.logs import open_logs
from sysdelta.domain.errors import LogFormatError, LogSelectionError, StoreAccessError
from sysdelta.domain.procmon import LogEvent

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from sysdelta.application.ports import OpenLogs

pytestmark = pytest.mark.os_agnostic

_COLUMNS = ("Process Name", "Operation", "Path", "Result", "Detail")


def _pml(path: Path, *seconds: int) -> Path:
    """Write a PML with one event at each of *seconds*; the path of an event names its log."""
    events = [
        EventSpec(operation="CloseFile", path=path.name, filetime=NEW_YEAR + second * 10_000_000) for second in seconds
    ]
    return write_pml(path, processes=(APP,), events=events)


def _csv(path: Path) -> Path:
    event = EventSpec(operation="CloseFile", path=path.name)
    return write_csv_log(path, processes=(APP,), events=[event], columns=_COLUMNS)


def _order(paths: Sequence[Path]) -> list[str]:
    """Return the paths of the events, in the order the logs come."""
    opener: OpenLogs = open_logs
    with opener(paths) as logs:
        return [item.path for log in logs for item in log.items() if isinstance(item, LogEvent)]


def test_pml_logs_come_in_the_order_of_their_first_events(tmp_path: Path) -> None:
    third, first, second = (_pml(tmp_path / f"{second}.pml", second) for second in (30, 10, 20))

    assert _order([third, first, second]) == ["10.pml", "20.pml", "30.pml"]


def test_a_pml_log_without_events_changes_no_order(tmp_path: Path) -> None:
    empty, late, early = _pml(tmp_path / "empty.pml"), _pml(tmp_path / "late.pml", 2), _pml(tmp_path / "early.pml", 1)

    with open_logs([empty, late, early]) as logs:
        assert [log.first_time_ns is None for log in logs] == [False, False, True]
    assert _order([late, empty, early]) == ["early.pml", "late.pml"]


def test_csv_logs_stay_in_the_given_order(tmp_path: Path) -> None:
    paths = [_csv(tmp_path / name) for name in ("b.csv", "a.csv", "c.csv")]

    assert _order(paths) == ["b.csv", "a.csv", "c.csv"]


def test_the_kind_is_told_by_the_content_not_the_name(tmp_path: Path) -> None:
    assert _order([_pml(tmp_path / "log.csv", 1)]) == ["log.csv"]
    assert _order([_csv(tmp_path / "log.pml")]) == ["log.pml"]


def test_logs_of_two_kinds_are_refused(tmp_path: Path) -> None:
    paths = [_pml(tmp_path / "a.pml", 1), _pml(tmp_path / "b.pml", 2), _csv(tmp_path / "c.csv")]

    with pytest.raises(LogSelectionError) as caught, open_logs(paths):
        pass

    assert str(paths[0]) in str(caught.value)
    assert str(paths[2]) in str(caught.value)
    assert not any(map(is_open_here, paths))


@pytest.mark.parametrize("name", ["log.pml", "log.csv"])
def test_one_file_given_twice_is_refused_however_it_is_spelled(tmp_path: Path, name: str) -> None:
    (tmp_path / "sub").mkdir()
    path = _pml(tmp_path / name, 1) if name == "log.pml" else _csv(tmp_path / name)
    again = tmp_path / "sub" / ".." / name
    linked = tmp_path / "linked"
    os.link(path, linked)

    for other in (path, again, linked):
        with pytest.raises(LogSelectionError) as caught, open_logs([path, other]):
            pass
        assert str(other) in str(caught.value)


def test_two_files_of_the_same_content_are_two_logs(tmp_path: Path) -> None:
    path = _csv(tmp_path / "a.csv")
    copy = tmp_path / "b.csv"
    copy.write_bytes(path.read_bytes())

    assert _order([path, copy]) == ["a.csv", "a.csv"]


def test_the_logs_are_closed_when_the_block_ends(tmp_path: Path) -> None:
    paths = [_pml(tmp_path / f"{second}.pml", second) for second in (1, 2)]

    with open_logs(paths) as logs:
        assert len(logs) == 2

    assert not any(map(is_open_here, paths))
    for path in paths:
        path.unlink()


def _fail_inside(paths: Sequence[Path]) -> None:
    with open_logs(paths) as logs:
        assert len(logs) == len(paths)
        raise KeyError("the block")


def test_the_logs_are_closed_when_the_block_fails(tmp_path: Path) -> None:
    paths = [_csv(tmp_path / name) for name in ("a.csv", "b.csv")]

    with pytest.raises(KeyError):
        _fail_inside(paths)

    assert not any(map(is_open_here, paths))
    for path in paths:
        path.unlink()


def test_the_opened_logs_are_closed_when_a_later_one_is_refused(tmp_path: Path) -> None:
    good = _pml(tmp_path / "good.pml", 1)
    bad = write_pml(tmp_path / "bad.pml", processes=(APP,), events=[EventSpec(operation="CloseFile")], version=8)

    with pytest.raises(LogFormatError), open_logs([good, bad]):
        pass

    assert not any(map(is_open_here, (good, bad)))
    good.unlink()
    bad.unlink()


def test_a_log_that_is_not_there_is_an_access_error(tmp_path: Path) -> None:
    missing = tmp_path / "missing.pml"

    with pytest.raises(StoreAccessError) as caught, open_logs([_pml(tmp_path / "log.pml", 1), missing]):
        pass

    assert str(missing) in str(caught.value)


@pytest.mark.parametrize("data", [b"", b"PML"])
def test_a_file_too_short_to_be_a_log_is_refused(tmp_path: Path, data: bytes) -> None:
    path = tmp_path / "log.pml"
    path.write_bytes(data)

    with pytest.raises(LogFormatError), open_logs([path]):
        pass
