r"""The registry part of ``take_snapshot``: its order, its warnings and what it keeps in memory."""

from __future__ import annotations

import tracemalloc
from contextlib import contextmanager
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from registry_factory import key, value
from snapshot_fakes import FakeReading, FakeSink, Harness, snapshot_request

from sysdelta.application.models import Notice, RegistryRequest, RootRequest
from sysdelta.application.registry import UnreadKeys, registry_batches
from sysdelta.application.snapshot import take_snapshot
from sysdelta.domain.enums import NoticeCode, SourceKind
from sysdelta.domain.errors import DuplicateRootLabelError, RegistrySourceError
from sysdelta.domain.registry import RegistryKeyFailure, RegistryKeyRecord

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator

    from sysdelta.application.models import SnapshotResult
    from sysdelta.application.ports import RegistryReading
    from sysdelta.domain.records import RootInfo
    from sysdelta.domain.registry import RegistryItem

pytestmark = pytest.mark.os_agnostic

REQUEST = RegistryRequest(live=True)


def _sink(harness: Harness) -> FakeSink:
    assert harness.sink is not None
    return harness.sink


def _unread(number: int, path: str) -> RegistryKeyRecord:
    return RegistryKeyRecord(key_no=number, path=path, last_write=None, error="Denied", unread=True)


def _messages(result: SnapshotResult) -> list[str]:
    return [notice.message for notice in result.notices if notice.code is NoticeCode.REGISTRY_UNREAD]


def test_a_snapshot_without_a_registry_opens_none() -> None:
    harness = Harness()
    take_snapshot(snapshot_request(), ports=harness.ports())
    assert harness.registry_asked == []


def test_a_snapshot_can_hold_the_registry_alone() -> None:
    harness = Harness(reading=FakeReading({"HKLM\\A": [key(0, ""), value(0, "n")], "HKLM\\B": [key(0, "")]}))
    result = take_snapshot(snapshot_request(roots=(), registry=REQUEST), ports=harness.ports())

    assert harness.registry_asked == [REQUEST]
    assert [(summary.info.label, summary.entries, summary.errors) for summary in result.roots] == [
        ("HKLM\\A", 2, 0),
        ("HKLM\\B", 1, 0),
    ]
    assert _sink(harness).registry == [(1, (key(0, ""), value(0, "n"))), (2, (key(0, ""),))]
    assert harness.inside_asked == []


def test_the_registry_is_read_and_closed_before_the_files() -> None:
    log: list[str] = []

    class Reading(FakeReading):
        def walk(self, root: RootInfo) -> Iterator[RegistryItem]:
            log.append("registry")
            yield from super().walk(root)

    @contextmanager
    def open_registry(request: RegistryRequest) -> Generator[RegistryReading]:
        del request
        log.append("open")
        yield Reading({"HKLM\\A": [key(0, "")]})
        log.append("close")

    harness = Harness(events=log)
    ports = replace(harness.ports(), open_registry=open_registry)
    result = take_snapshot(snapshot_request(registry=REQUEST), ports=ports)

    assert log == ["open", "create", "registry", "close", "walk"]
    assert [summary.info.label for summary in result.roots] == ["HKLM\\A", "/opt/tree"]
    assert [summary.entries for summary in result.roots] == [1, 20]


def test_a_label_used_by_files_and_a_hive_is_refused_before_any_file_is_created() -> None:
    harness = Harness(reading=FakeReading({"data": [key(0, "")]}))
    request = snapshot_request(RootRequest(path="/opt/a", label="data"), registry=REQUEST)
    with pytest.raises(DuplicateRootLabelError, match="data"):
        take_snapshot(request, ports=harness.ports())
    assert harness.created == []


def test_a_registry_that_cannot_be_opened_leaves_no_file() -> None:
    harness = Harness()

    @contextmanager
    def refuse(request: RegistryRequest) -> Generator[RegistryReading]:
        del request
        raise RegistrySourceError("cannot read the hive")
        yield FakeReading()

    with pytest.raises(RegistrySourceError, match="cannot read the hive"):
        take_snapshot(snapshot_request(registry=REQUEST), ports=replace(harness.ports(), open_registry=refuse))
    assert harness.created == []


def test_an_interrupt_in_the_registry_discards_the_snapshot_and_closes_the_registry() -> None:
    closed: list[bool] = []

    class Reading(FakeReading):
        def walk(self, root: RootInfo) -> Iterator[RegistryItem]:
            yield from super().walk(root)
            raise KeyboardInterrupt

    @contextmanager
    def open_registry(request: RegistryRequest) -> Generator[RegistryReading]:
        del request
        try:
            yield Reading({"HKLM\\A": [key(0, "")]})
        finally:
            closed.append(True)

    harness = Harness()
    with pytest.raises(KeyboardInterrupt):
        take_snapshot(snapshot_request(registry=REQUEST), ports=replace(harness.ports(), open_registry=open_registry))
    assert closed == [True]
    assert _sink(harness).aborted
    assert harness.walked == []


def test_the_warnings_of_the_reading_come_first() -> None:
    notice = Notice(code=NoticeCode.HIVE_DAMAGED, message="left out 1 damaged record")
    harness = Harness(errors_every=20, reading=FakeReading({"HKLM\\A": [_unread(0, "")]}, notices=(notice,)))
    result = take_snapshot(snapshot_request(registry=REQUEST), ports=harness.ports())

    assert [item.code for item in result.notices] == [
        NoticeCode.HIVE_DAMAGED,
        NoticeCode.REGISTRY_UNREAD,
        NoticeCode.ENTRY_ERRORS,
    ]
    assert result.notices[2].message == "1 entries could not be read; see the error column"


def test_unread_keys_are_counted_once_each_and_the_first_few_named() -> None:
    failure = RegistryKeyFailure(key_no=1, error="Denied", unread=True)
    items: list[RegistryItem] = [key(0, ""), key(1, "A"), failure, _unread(2, "A\\x"), key(3, "A\\y"), failure]
    items += [key(4, "AB"), RegistryKeyFailure(key_no=4, error="damaged", unread=False)]
    items += [_unread(5, "B"), _unread(6, "C"), RegistryKeyFailure(key_no=0, error="Denied", unread=True)]
    harness = Harness(reading=FakeReading({"HKLM\\R": items}))
    result = take_snapshot(snapshot_request(roots=(), registry=REQUEST), ports=harness.ports())

    assert _messages(result) == [
        "5 registry keys could not be read whole: HKLM\\R\\A, HKLM\\R\\A\\x, HKLM\\R\\B and 2 more; "
        "what lies below is not recorded, see the error column"
    ]


def test_a_failure_after_the_keys_below_names_its_own_key() -> None:
    items: list[RegistryItem] = [key(0, ""), key(1, "A"), key(2, "A\\b"), key(3, "A\\b\\c")]
    items.append(RegistryKeyFailure(key_no=1, error="Denied", unread=True))
    harness = Harness(reading=FakeReading({"HKLM\\R": items}))
    result = take_snapshot(snapshot_request(roots=(), registry=REQUEST), ports=harness.ports())
    assert _messages(result)[0].startswith("1 registry key could not be read whole: HKLM\\R\\A;")


def test_the_running_registry_gets_a_hint_on_reading_more() -> None:
    """The hint must hold for a run that has administrator rights already, so it asks for nothing."""
    reading = FakeReading({"HKLM\\SAM": [_unread(0, "")]}, source_kind=SourceKind.REGISTRY)
    result = take_snapshot(snapshot_request(roots=(), registry=REQUEST), ports=Harness(reading=reading).ports())
    assert "HKLM\\SAM; what lies below" in _messages(result)[0]
    assert _messages(result)[0].endswith(
        "see the error column. Without administrator rights (an elevated command prompt) fewer keys can be read; "
        "SAM and SECURITY need --protected-hives"
    )


def test_batches_end_at_their_rows_and_at_their_bytes() -> None:
    small = [value(0, "n", b"1")] * 5
    assert [len(batch) for batch in registry_batches(iter(small), max_rows=2)] == [2, 2, 1]
    large = [value(0, "n", b"1" * 9)] * 5
    assert [len(batch) for batch in registry_batches(iter(large), max_rows=100, max_bytes=20)] == [2, 2, 1]
    names = [key(number, "p" * 10) for number in range(4)]
    assert [len(batch) for batch in registry_batches(iter(names), max_rows=100, max_bytes=20)] == [2, 2]


def test_a_batch_is_passed_on_before_the_next_item_is_read() -> None:
    read: list[int] = []

    def items() -> Iterator[RegistryItem]:
        for number in range(10):
            read.append(number)
            yield key(number, "k")

    batches = registry_batches(items(), max_rows=3)
    next(batches)
    assert read == [0, 1, 2]


def test_the_registry_is_written_in_batches() -> None:
    items: list[RegistryItem] = [key(number, "k") for number in range(5)]
    harness = Harness(reading=FakeReading({"HKLM\\A": items}))
    take_snapshot(snapshot_request(roots=(), registry=REQUEST, batch_rows=2), ports=harness.ports())
    assert [len(batch) for _, batch in _sink(harness).registry] == [2, 2, 1]


def _peak_of_counting(keys: int) -> int:
    """The most memory it takes to count *keys* unread keys that lie side by side."""
    unread = UnreadKeys()
    items = (_unread(number, f"key{number:06d}") for number in range(keys))
    tracemalloc.start()
    try:
        for _item in unread.watch("H", items):
            pass
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert unread.tally.count == keys
    return peak


def test_counting_unread_keys_holds_only_the_keys_on_the_current_path() -> None:
    _peak_of_counting(10)
    small, large = _peak_of_counting(200), _peak_of_counting(5_000)
    assert large - small < 100_000, (small, large)
