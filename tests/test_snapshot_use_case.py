"""The ``take_snapshot`` use case, driven through its ports with small fakes."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

import pytest
from fs_walk_helpers import ignore_boundary, ignore_own_entry, ignore_self_path

from sysdelta.adapters.store.snapshot import create_snapshot, open_snapshot
from sysdelta.application.models import (
    KEEP_TEXT_MAX_BYTES,
    ContentPlan,
    RootCounts,
    RootRequest,
    SnapshotRequest,
    WalkedEntry,
    WalkPlan,
)
from sysdelta.application.snapshot import (
    BATCH_TEXT_MAX_BYTES,
    IN_FLIGHT_TEXT_MAX_BYTES,
    ReadWindow,
    RecordBatch,
    SnapshotPorts,
    take_snapshot,
)
from sysdelta.domain.enums import Capability, EntryKind, HashAlgorithm, NoticeCode, OwnRole, SourceKind
from sysdelta.domain.errors import DuplicateRootLabelError, OutputExistsError
from sysdelta.domain.records import FileRecord, OwnEntry, RootInfo, SnapshotMeta

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

    from sysdelta.application.ports import SnapshotSink
    from sysdelta.domain.registry import RegistryItem

OUTPUT = "/opt/out/snap.sdsnap"


@dataclass
class FakeSink:
    """Counts what the use case writes and how it ends."""

    produced: list[int]
    partial_path: Path
    batches: list[int] = field(default_factory=list[int])
    roots: list[RootInfo] = field(default_factory=list[RootInfo])
    written: int = 0
    max_gap: int = 0
    meta: SnapshotMeta | None = None
    aborted: bool = False
    records: list[FileRecord] = field(default_factory=list[FileRecord])
    by_root: dict[int, list[FileRecord]] = field(default_factory=dict[int, list[FileRecord]])
    leftovers: tuple[Path, ...] = ()
    leftover_error: OSError | None = None
    registry: list[tuple[int, tuple[RegistryItem, ...]]] = field(
        default_factory=list["tuple[int, tuple[RegistryItem, ...]]"]
    )
    own: dict[int, tuple[OwnEntry, ...]] = field(default_factory=dict[int, "tuple[OwnEntry, ...]"])

    def add_registry_items(self, root_id: int, items: Sequence[RegistryItem]) -> None:
        self.registry.append((root_id, tuple(items)))

    def add_own_entries(self, root_id: int, entries: Sequence[OwnEntry]) -> None:
        self.own[root_id] = tuple(entries)

    def leftover_partials(self) -> Iterator[Path]:
        yield from self.leftovers
        if self.leftover_error is not None:
            raise self.leftover_error

    def add_root(self, info: RootInfo) -> int:
        self.roots.append(info)
        self.by_root[len(self.roots)] = []
        return len(self.roots)

    def add_files(self, root_id: int, records: Sequence[FileRecord]) -> None:
        self.by_root[root_id].extend(records)
        self.max_gap = max(self.max_gap, self.produced[0] - self.written)
        self.batches.append(len(records))
        self.written += len(records)
        self.records.extend(records)

    def finish(self, meta: SnapshotMeta) -> Mapping[int, RootCounts]:
        self.meta = meta
        return {
            root_id: RootCounts(
                entries=len(self.by_root[root_id]),
                errors=sum(record.error is not None for record in self.by_root[root_id]),
            )
            for root_id in range(1, len(self.roots) + 1)
        }

    def abort(self) -> None:
        self.aborted = True


@dataclass
class Harness:
    """The fakes behind every port, plus what they observed."""

    records_per_root: int = 20
    interrupt_after: int | None = None
    fail_read: bool = False
    create_error: Exception | None = None
    text: str | None = None
    errors_every: int = 0
    size: int | None = 1
    kind: EntryKind = EntryKind.FILE
    boundaries: tuple[str, ...] = ()
    #: Describe every root with the Windows capability, as ``describe_root`` does on Windows.
    windows_roots: bool = False
    inside_roots: tuple[str, ...] | None = None
    inside_asked: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    produced: list[int] = field(default_factory=lambda: [0])
    created: list[tuple[Path, bool]] = field(default_factory=list[tuple[Path, bool]])
    walked: list[WalkPlan] = field(default_factory=list[WalkPlan])
    content_plans: list[ContentPlan] = field(default_factory=list[ContentPlan])
    sink: FakeSink | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)
    slow_read_seconds: float = 0.0
    read_started: threading.Event = field(default_factory=threading.Event)
    reads_given_up: int = 0
    should_stop: Callable[[], bool] | None = None
    leftovers: tuple[Path, ...] = ()
    leftover_error: OSError | None = None
    self_spellings: tuple[tuple[str, str], ...] = ()
    #: The own entries the walk of each root path reports.
    own_reports: dict[str, tuple[OwnEntry, ...]] = field(default_factory=dict[str, "tuple[OwnEntry, ...]"])

    def describe_root(
        self, path: str, *, label: str | None, source_kind: SourceKind, ignore_case: bool | None
    ) -> RootInfo:
        return RootInfo(
            label=label if label is not None else path,
            source_kind=source_kind,
            os_path=path,
            fs_type="fakefs",
            case_insensitive=bool(ignore_case),
            capabilities=frozenset({Capability.WIN_ATTRIBUTES}) if self.windows_roots else frozenset(),
        )

    def walk_files(
        self,
        root: RootInfo,
        *,
        plan: WalkPlan,
        on_boundary: Callable[[str], None] = ignore_boundary,
        on_self_path: Callable[[str, str], None] = ignore_self_path,
        on_own_entry: Callable[[OwnEntry], None] = ignore_own_entry,
    ) -> Iterator[WalkedEntry]:
        self.walked.append(plan)
        for own_entry in self.own_reports.get(root.os_path, ()):
            on_own_entry(own_entry)
        for boundary in self.boundaries:
            on_boundary(f"{root.os_path}/{boundary}")
        for skip_path, spelled in self.self_spellings:
            on_self_path(skip_path, spelled)
        for index in range(self.records_per_root):
            if self.interrupt_after is not None and index == self.interrupt_after:
                raise KeyboardInterrupt
            self.produced[0] += 1
            error = "PermissionError" if self.errors_every and index % self.errors_every == 0 else None
            record = FileRecord(rel_path=f"f{index}", kind=self.kind, size=self.size, error=error)
            yield WalkedEntry(os_path=f"{root.os_path}/f{index}", record=record, device=None)

    def content_reader(self, *, should_stop: Callable[[], bool]) -> Callable[..., FileRecord]:
        """The reader factory: keeps the run's stop check for :meth:`read_content`."""
        self.should_stop = should_stop
        return self.read_content

    def _read_slowly(self) -> None:
        """Stand for a large file: read until the stop check answers True or the time is up."""
        self.read_started.set()
        deadline = time.monotonic() + self.slow_read_seconds
        while time.monotonic() < deadline:
            if self.should_stop is not None and self.should_stop():
                self.reads_given_up += 1
                return
            time.sleep(0.01)

    def read_content(self, entry: WalkedEntry, *, plan: ContentPlan) -> FileRecord:
        record = entry.record
        with self.lock:
            self.content_plans.append(plan)
        if self.slow_read_seconds:
            self._read_slowly()
        if self.fail_read:
            raise RuntimeError("worker failed")
        if self.text is not None:
            return FileRecord(rel_path=record.rel_path, kind=record.kind, size=record.size, text_content=self.text)
        return record

    def create_snapshot(self, output: Path, *, force: bool) -> SnapshotSink:
        self.created.append((output, force))
        if self.create_error is not None:
            raise self.create_error
        self.sink = FakeSink(
            produced=self.produced,
            partial_path=output.with_name(output.name + ".run1.partial"),
            leftovers=self.leftovers,
            leftover_error=self.leftover_error,
        )
        return self.sink

    def host_facts(self) -> tuple[str, str, str]:
        return ("host-a", "linux", "Linux-test")

    def is_inside_root(self, path: str, root: RootInfo) -> bool:
        """The roots named in ``inside_roots`` hold the output; by default a textual prefix rule."""
        self.inside_asked.append((path, root.os_path))
        if self.inside_roots is not None:
            return root.os_path in self.inside_roots
        return root.os_path == "/" or path.startswith(root.os_path + "/")

    def ports(self) -> SnapshotPorts:
        return SnapshotPorts(
            describe_root=self.describe_root,
            walk_files=self.walk_files,
            content_reader=self.content_reader,
            create_snapshot=self.create_snapshot,
            host_facts=self.host_facts,
            is_inside_root=self.is_inside_root,
        )


def _request(*roots: RootRequest, **options: object) -> SnapshotRequest:
    root_requests = roots or (RootRequest(path="/opt/tree"),)
    base = SnapshotRequest(output=cast("Path", PurePosixPath(OUTPUT)), roots=root_requests, tool_version="9.9.9")
    return replace(base, **options)


def _sink(harness: Harness) -> FakeSink:
    assert harness.sink is not None
    return harness.sink


@pytest.mark.os_agnostic
def test_the_walker_is_consumed_lazily_with_bounded_in_flight_work() -> None:
    harness = Harness(records_per_root=5000)

    take_snapshot(_request(hash_workers=2, batch_rows=50), ports=harness.ports())

    sink = _sink(harness)
    assert sink.written == 5000
    assert sink.max_gap <= 2 * 2 + 50 + 1


@pytest.mark.os_agnostic
def test_batches_never_exceed_batch_rows() -> None:
    harness = Harness(records_per_root=1234)

    take_snapshot(_request(hash_workers=3, batch_rows=100), ports=harness.ports())

    sink = _sink(harness)
    assert max(sink.batches) == 100
    assert sum(sink.batches) == 1234
    assert [record.rel_path for record in sink.records] == [f"f{index}" for index in range(1234)]


@pytest.mark.os_agnostic
def test_an_interrupt_in_the_walk_aborts_and_propagates() -> None:
    harness = Harness(records_per_root=100, interrupt_after=10)

    with pytest.raises(KeyboardInterrupt):
        take_snapshot(_request(), ports=harness.ports())

    sink = _sink(harness)
    assert sink.aborted
    assert sink.meta is None


@pytest.mark.os_agnostic
def test_a_failure_in_a_worker_aborts_and_propagates() -> None:
    harness = Harness(fail_read=True)

    with pytest.raises(RuntimeError, match="worker failed"):
        take_snapshot(_request(), ports=harness.ports())

    sink = _sink(harness)
    assert sink.aborted
    assert sink.meta is None


@pytest.mark.os_agnostic
def test_an_interrupt_gives_up_a_read_in_flight_instead_of_waiting_for_its_end() -> None:
    # The read stands for a file that takes 20 s to read; the interrupt comes once it started.
    harness = Harness(slow_read_seconds=20.0)

    def walk(
        root: RootInfo,
        *,
        plan: WalkPlan,
        on_boundary: Callable[[str], None] = ignore_boundary,
        on_self_path: Callable[[str, str], None] = ignore_self_path,
    ) -> Iterator[WalkedEntry]:
        del plan, on_boundary, on_self_path
        record = FileRecord(rel_path="large.bin", kind=EntryKind.FILE, size=1)
        yield WalkedEntry(os_path=f"{root.os_path}/large.bin", record=record, device=None)
        assert harness.read_started.wait(10)
        raise KeyboardInterrupt

    ports = replace(harness.ports(), walk_files=walk)
    started = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        take_snapshot(_request(), ports=ports)
    assert time.monotonic() - started < 5
    assert harness.reads_given_up == 1
    assert _sink(harness).aborted


@pytest.mark.os_agnostic
def test_duplicate_labels_are_refused_before_any_file_is_created() -> None:
    harness = Harness()
    roots = (RootRequest(path="/opt/a", label="data"), RootRequest(path="/opt/b", label="data"))

    with pytest.raises(DuplicateRootLabelError, match="data"):
        take_snapshot(_request(*roots), ports=harness.ports())

    assert harness.created == []


@pytest.mark.os_agnostic
def test_the_output_is_checked_before_any_root_is_walked() -> None:
    harness = Harness(create_error=OutputExistsError(f"{OUTPUT} exists"))

    with pytest.raises(OutputExistsError):
        take_snapshot(_request(force=False), ports=harness.ports())

    assert harness.created == [(PurePosixPath(OUTPUT), False)]
    assert harness.walked == []


@pytest.mark.os_agnostic
def test_meta_carries_the_options_and_self_paths() -> None:
    harness = Harness()
    request = _request(
        hash_algorithm=HashAlgorithm.XXH3,
        max_hash_size=1000,
        keep_text_under=500,
        excludes=("*.log", "!keep.log"),
        one_file_system=True,
        signatures=True,
        system=True,
        force=True,
        read_chunk_bytes=8192,
    )

    result = take_snapshot(request, ports=harness.ports())

    meta = _sink(harness).meta
    assert meta is not None
    assert meta.tool_version == "9.9.9"
    assert (meta.host, meta.os, meta.os_release) == ("host-a", "linux", "Linux-test")
    assert meta.hash_algorithm is HashAlgorithm.XXH3
    assert meta.self_paths == (OUTPUT, OUTPUT + ".run1.partial")
    assert meta.atime_policy == "o_noatime_where_permitted"
    assert meta.options.max_hash_size == 1000
    assert meta.options.keep_text_under == 500
    assert meta.options.excludes == ("*.log", "!keep.log")
    assert meta.options.one_file_system
    assert meta.options.signatures
    assert meta.options.system
    assert (meta.started_utc, meta.finished_utc) == (result.started_utc, result.finished_utc)
    assert meta.started_utc.endswith("Z")
    assert meta.started_utc <= meta.finished_utc
    assert harness.created == [(PurePosixPath(OUTPUT), True)]
    assert harness.content_plans[0] == ContentPlan(
        algorithm=HashAlgorithm.XXH3, max_hash_size=1000, keep_text_under=500, chunk_bytes=8192
    )
    assert harness.walked[0].excludes == ("*.log", "!keep.log")
    assert harness.walked[0].one_file_system
    assert harness.walked[0].skip_paths == (OUTPUT, OUTPUT + ".run1.partial")


@pytest.mark.os_agnostic
def test_meta_adds_the_spelling_a_walk_gave_the_output_once() -> None:
    partial = OUTPUT + ".run1.partial"
    inside = "/opt/tree/link/snap.sdsnap"
    spellings = ((OUTPUT, inside), (OUTPUT, OUTPUT), (partial, "/opt/tree/link/snap.sdsnap.run1.partial"))
    harness = Harness(records_per_root=1, self_spellings=spellings)
    request = _request(RootRequest(path="/opt/tree", label="a"), RootRequest(path="/opt/tree2", label="b"))

    take_snapshot(request, ports=harness.ports())

    meta = _sink(harness).meta
    assert meta is not None
    assert meta.self_paths == (OUTPUT, partial, inside)


@pytest.mark.os_agnostic
def test_the_own_entries_a_walk_reports_are_stored_per_root_each_once() -> None:
    folder = OwnEntry(rel_path="out", role=OwnRole.FOLDER)
    file = OwnEntry(rel_path="out/snap.sdsnap", role=OwnRole.FILE)
    other = OwnEntry(rel_path="snap.sdsnap", role=OwnRole.FILE)
    harness = Harness(own_reports={"/opt/tree": (folder, file, folder, file), "/opt/tree2": (other,)})
    request = _request(*(RootRequest(path=path, label=path) for path in ("/opt/tree", "/opt/tree2", "/opt/tree3")))

    take_snapshot(request, ports=harness.ports())

    assert _sink(harness).own == {1: (folder, file), 2: (other,)}


@pytest.mark.os_agnostic
def test_atime_policy_is_not_guaranteed_off_linux() -> None:
    harness = Harness()
    ports = SnapshotPorts(
        describe_root=harness.describe_root,
        walk_files=harness.walk_files,
        content_reader=harness.content_reader,
        create_snapshot=harness.create_snapshot,
        host_facts=lambda: ("host-b", "win32", "Windows-11"),
        is_inside_root=harness.is_inside_root,
    )

    take_snapshot(_request(), ports=ports)

    meta = _sink(harness).meta
    assert meta is not None
    assert meta.atime_policy == "not_guaranteed"


@pytest.mark.os_agnostic
def test_notices_come_in_the_pinned_order() -> None:
    harness = Harness(errors_every=5, records_per_root=20)
    request = SnapshotRequest(
        output=cast("Path", PurePosixPath("/opt/tree/sub/out.sdsnap")),
        roots=(RootRequest(path="/opt/tree"),),
        tool_version="1",
        signatures=True,
    )

    result = take_snapshot(request, ports=harness.ports())

    assert [notice.code for notice in result.notices] == [
        NoticeCode.OUTPUT_INSIDE_ROOT,
        NoticeCode.SIGNATURES_UNAVAILABLE,
        NoticeCode.ENTRY_ERRORS,
    ]
    assert result.notices[0].message == (
        "output /opt/tree/sub/out.sdsnap is inside scanned root /opt/tree; writing it changes the "
        "examined disk. Write to a location outside the scanned roots for a clean snapshot."
    )
    assert result.notices[1].message == (
        "signature status is not available from this source yet; it is recorded as not comparable"
    )
    assert result.notices[2].message == "4 entries could not be read; see the error column"
    assert [(summary.entries, summary.errors) for summary in result.roots] == [(20, 4)]


@pytest.mark.os_agnostic
def test_directories_on_another_filesystem_are_counted_in_one_notice_before_entry_errors() -> None:
    harness = Harness(errors_every=5, records_per_root=20, boundaries=("home", "boot/efi", "srv", "var/lib/x"))
    request = SnapshotRequest(
        output=cast("Path", PurePosixPath("/opt/out.sdsnap")),
        roots=(RootRequest(path="/opt/tree", label="a"), RootRequest(path="/opt/two", label="b")),
        tool_version="1",
        signatures=True,
        one_file_system=True,
    )

    result = take_snapshot(request, ports=harness.ports())

    assert [notice.code for notice in result.notices] == [
        NoticeCode.SIGNATURES_UNAVAILABLE,
        NoticeCode.MOUNTS_SKIPPED,
        NoticeCode.ENTRY_ERRORS,
    ]
    assert result.notices[1].message == (
        "8 directories lie on another filesystem and were not descended into: /opt/tree/home, "
        "/opt/tree/boot/efi, /opt/tree/srv and 5 more; give each filesystem as its own --path root "
        "to include it"
    )


def _leftover(token: str) -> Path:
    return cast("Path", PurePosixPath(f"/opt/tree/sub/out.sdsnap.{token}.partial"))


@pytest.mark.os_agnostic
def test_leftover_partial_files_are_counted_in_one_notice_after_output_inside_root() -> None:
    leftovers = tuple(_leftover(f"{index:016x}") for index in range(5))
    harness = Harness(records_per_root=2, leftovers=leftovers)
    request = SnapshotRequest(
        output=cast("Path", PurePosixPath("/opt/tree/sub/out.sdsnap")),
        roots=(RootRequest(path="/opt/tree"),),
        tool_version="1",
        signatures=True,
    )

    result = take_snapshot(request, ports=harness.ports())

    assert [notice.code for notice in result.notices] == [
        NoticeCode.OUTPUT_INSIDE_ROOT,
        NoticeCode.LEFTOVER_PARTIALS,
        NoticeCode.SIGNATURES_UNAVAILABLE,
    ]
    assert result.notices[1].message == (
        "5 partial files of this output lie beside it, left by runs that stopped or written by a run "
        "still in progress: /opt/tree/sub/out.sdsnap.0000000000000000.partial, "
        "/opt/tree/sub/out.sdsnap.0000000000000001.partial, "
        "/opt/tree/sub/out.sdsnap.0000000000000002.partial and 2 more; sysdelta never deletes them, "
        "remove each one no run is writing"
    )


@pytest.mark.os_agnostic
def test_one_leftover_partial_file_is_named_in_the_singular() -> None:
    leftover = cast("Path", PurePosixPath(OUTPUT + ".0123456789abcdef.partial"))
    harness = Harness(records_per_root=1, leftovers=(leftover,))

    result = take_snapshot(_request(), ports=harness.ports())

    assert [notice.code for notice in result.notices] == [NoticeCode.LEFTOVER_PARTIALS]
    assert result.notices[0].message == (
        "1 partial file of this output lies beside it, left by a run that stopped or written by a run "
        f"still in progress: {leftover}; sysdelta never deletes it, "
        "remove it if no run is writing it"
    )


@pytest.mark.os_agnostic
def test_a_directory_that_cannot_be_searched_for_leftover_partials_is_reported() -> None:
    harness = Harness(records_per_root=1, leftover_error=PermissionError(13, "denied"))

    result = take_snapshot(_request(), ports=harness.ports())

    assert [notice.code for notice in result.notices] == [NoticeCode.LEFTOVER_PARTIALS]
    assert result.notices[0].message == (
        f"the directory of output {OUTPUT} could not be searched for partial files that earlier runs "
        "left (PermissionError)"
    )
    assert _sink(harness).meta is not None


@pytest.mark.os_agnostic
def test_a_search_for_leftover_partials_cut_short_names_what_it_found_and_why_it_stopped() -> None:
    leftover = cast("Path", PurePosixPath(OUTPUT + ".0123456789abcdef.partial"))
    harness = Harness(records_per_root=1, leftovers=(leftover,), leftover_error=OSError(5, "io"))

    result = take_snapshot(_request(), ports=harness.ports())

    assert [notice.code for notice in result.notices] == [NoticeCode.LEFTOVER_PARTIALS]
    assert result.notices[0].message.endswith(
        "remove it if no run is writing it; the directory could not be searched to the end (OSError)"
    )


@pytest.mark.os_agnostic
def test_no_mount_notice_when_every_directory_was_descended_into() -> None:
    harness = Harness(records_per_root=3)

    result = take_snapshot(_request(one_file_system=True), ports=harness.ports())

    assert NoticeCode.MOUNTS_SKIPPED not in [notice.code for notice in result.notices]


@pytest.mark.os_agnostic
def test_output_inside_root_is_decided_by_the_port_and_names_the_first_root_holding_it() -> None:
    harness = Harness(records_per_root=1, inside_roots=("/opt/two",))
    request = SnapshotRequest(
        output=cast("Path", PurePosixPath("/opt/link/out.sdsnap")),
        roots=(RootRequest(path="/opt/one", label="a"), RootRequest(path="/opt/two", label="b")),
        tool_version="1",
    )

    result = take_snapshot(request, ports=harness.ports())

    assert [notice.code for notice in result.notices] == [NoticeCode.OUTPUT_INSIDE_ROOT]
    assert result.notices[0].message.startswith("output /opt/link/out.sdsnap is inside scanned root /opt/two;")
    assert harness.inside_asked == [("/opt/link/out.sdsnap", "/opt/one"), ("/opt/link/out.sdsnap", "/opt/two")]


@pytest.mark.os_agnostic
def test_each_root_is_summarised_in_request_order() -> None:
    harness = Harness(records_per_root=3)
    roots = (
        RootRequest(path="/opt/b", label="b"),
        RootRequest(path="/opt/a", label="a", source_kind=SourceKind.LIVE),
    )

    result = take_snapshot(_request(*roots), ports=harness.ports())

    assert [summary.info.label for summary in result.roots] == ["b", "a"]
    assert result.roots[1].info.source_kind is SourceKind.LIVE
    assert [summary.entries for summary in result.roots] == [3, 3]
    assert result.notices == ()
    assert result.output == PurePosixPath(OUTPUT)


@pytest.mark.os_agnostic
def test_a_batch_flushes_on_the_text_budget_before_the_row_count() -> None:
    batch = RecordBatch(max_rows=100, max_text_bytes=10)
    text_record = FileRecord(rel_path="t", kind=EntryKind.FILE, text_content="abcd")

    full = [batch.add(text_record) for _ in range(3)]

    assert full == [False, False, True]
    assert len(batch.take()) == 3
    assert len(batch) == 0


@pytest.mark.os_agnostic
def test_a_batch_holds_less_than_its_text_budget_plus_the_text_that_closed_it() -> None:
    """The budget is tested after the add: the text that reaches it is in the batch too."""
    batch = RecordBatch(max_rows=100, max_text_bytes=10)
    text_record = FileRecord(rel_path="t", kind=EntryKind.FILE, text_content="x" * 9)

    full = [batch.add(text_record), batch.add(text_record)]

    assert full == [False, True]
    assert sum(len(record.text_content or "") for record in batch.take()) == 18


@pytest.mark.os_agnostic
def test_a_batch_counts_text_in_utf8_bytes() -> None:
    batch = RecordBatch(max_rows=100, max_text_bytes=6)

    assert batch.add(FileRecord(rel_path="t", kind=EntryKind.FILE, text_content=chr(0x00E9) * 3))


@pytest.mark.os_agnostic
def test_a_batch_flushes_on_the_row_count_without_text() -> None:
    batch = RecordBatch(max_rows=2)
    record = FileRecord(rel_path="r", kind=EntryKind.FILE)

    assert [batch.add(record), batch.add(record)] == [False, True]


@pytest.mark.os_agnostic
def test_the_default_text_budget_is_64_mib() -> None:
    assert BATCH_TEXT_MAX_BYTES == 64 * 1024 * 1024


@pytest.mark.os_agnostic
def test_large_kept_text_is_written_before_the_row_count_is_reached() -> None:
    harness = Harness(records_per_root=10, text="x" * (BATCH_TEXT_MAX_BYTES // 4))

    take_snapshot(_request(hash_workers=1, batch_rows=1000), ports=harness.ports())

    assert _sink(harness).batches == [4, 4, 2]


@pytest.mark.os_agnostic
def test_kept_text_in_flight_is_bounded_by_bytes_not_only_by_worker_count() -> None:
    """Files that may keep text are not read ahead past the in-flight text budget."""
    keep_under = KEEP_TEXT_MAX_BYTES
    harness = Harness(records_per_root=200, size=keep_under - 1)

    take_snapshot(_request(hash_workers=8, batch_rows=1, keep_text_under=keep_under), ports=harness.ports())

    sink = _sink(harness)
    assert sink.written == 200
    fitting = IN_FLIGHT_TEXT_MAX_BYTES // (keep_under - 1)
    assert sink.max_gap <= fitting + 1, (sink.max_gap, fitting)


@pytest.mark.os_agnostic
def test_records_without_a_size_reserve_the_most_text_the_reader_keeps() -> None:
    """The reader keeps up to keep_text_under - 1 bytes for a record without a size; so does the window."""
    keep_under = KEEP_TEXT_MAX_BYTES
    harness = Harness(records_per_root=200, size=None)

    take_snapshot(_request(hash_workers=8, batch_rows=1, keep_text_under=keep_under), ports=harness.ports())

    sink = _sink(harness)
    assert sink.written == 200
    fitting = IN_FLIGHT_TEXT_MAX_BYTES // (keep_under - 1)
    assert sink.max_gap <= fitting + 1, (sink.max_gap, fitting)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("kind", [EntryKind.DIR, EntryKind.SYMLINK, EntryKind.OTHER])
def test_entries_the_reader_never_reads_reserve_no_text(kind: EntryKind) -> None:
    """A directory, link or other entry has no size and is never read, so it uses the whole window."""
    keep_under = KEEP_TEXT_MAX_BYTES
    harness = Harness(records_per_root=200, size=None, kind=kind)

    take_snapshot(_request(hash_workers=8, batch_rows=1, keep_text_under=keep_under), ports=harness.ports())

    sink = _sink(harness)
    assert sink.written == 200
    assert sink.max_gap > IN_FLIGHT_TEXT_MAX_BYTES // (keep_under - 1) + 1, sink.max_gap


@pytest.mark.os_agnostic
def test_files_already_carrying_an_error_reserve_no_text() -> None:
    """The reader returns an error row unread, so its unknown size reserves nothing."""
    keep_under = KEEP_TEXT_MAX_BYTES
    harness = Harness(records_per_root=200, size=None, errors_every=1)

    take_snapshot(_request(hash_workers=8, batch_rows=1, keep_text_under=keep_under), ports=harness.ports())

    sink = _sink(harness)
    assert sink.written == 200
    assert sink.max_gap > IN_FLIGHT_TEXT_MAX_BYTES // (keep_under - 1) + 1, sink.max_gap


@pytest.mark.os_agnostic
def test_files_too_large_to_keep_text_still_use_the_whole_window() -> None:
    harness = Harness(records_per_root=200, size=KEEP_TEXT_MAX_BYTES)

    take_snapshot(_request(hash_workers=8, batch_rows=1, keep_text_under=KEEP_TEXT_MAX_BYTES), ports=harness.ports())

    assert _sink(harness).max_gap > IN_FLIGHT_TEXT_MAX_BYTES // KEEP_TEXT_MAX_BYTES + 1


@pytest.mark.os_agnostic
def test_a_read_window_makes_room_on_its_text_budget_before_its_entry_count() -> None:
    window: ReadWindow[str] = ReadWindow(max_entries=100, max_text_bytes=10)
    window.add("a", text_bytes=4)
    window.add("b", text_bytes=6)
    assert not window.needs_room(text_bytes=0)
    assert window.needs_room(text_bytes=1)
    assert window.collect() == "a"
    assert not window.needs_room(text_bytes=4)
    assert window.needs_room(text_bytes=5)


@pytest.mark.os_agnostic
def test_a_read_window_makes_room_on_its_entry_count_without_text() -> None:
    window: ReadWindow[int] = ReadWindow(max_entries=2, max_text_bytes=10)
    window.add(1, text_bytes=0)
    assert not window.needs_room(text_bytes=0)
    window.add(2, text_bytes=0)
    assert window.needs_room(text_bytes=0)
    assert [window.collect(), window.collect()] == [1, 2]


@pytest.mark.os_agnostic
def test_an_empty_read_window_takes_an_entry_larger_than_its_budget() -> None:
    window: ReadWindow[str] = ReadWindow(max_entries=2, max_text_bytes=10)
    assert not window.needs_room(text_bytes=11)


@pytest.mark.os_agnostic
def test_the_in_flight_text_budget_is_64_mib() -> None:
    assert IN_FLIGHT_TEXT_MAX_BYTES == 64 * 1024 * 1024


@pytest.mark.os_agnostic
def test_a_walker_written_to_the_pinned_signature_is_called_without_the_report_keywords() -> None:
    # The port's pinned signature is (root, *, plan); the report keywords are optional, so a
    # walker that declares neither must be called without them and still be walked in full.
    harness = Harness()

    def walk(root: RootInfo, *, plan: WalkPlan) -> Iterator[WalkedEntry]:
        del plan
        record = FileRecord(rel_path="only.txt", kind=EntryKind.FILE, size=1)
        yield WalkedEntry(os_path=f"{root.os_path}/only.txt", record=record, device=None)

    result = take_snapshot(_request(), ports=replace(harness.ports(), walk_files=walk))

    assert [record.rel_path for record in _sink(harness).records] == ["only.txt"]
    assert result.notices == ()


@pytest.mark.os_agnostic
def test_a_walker_declaring_only_on_boundary_gets_only_that_keyword() -> None:
    harness = Harness()
    seen: list[str] = []

    def walk(root: RootInfo, *, plan: WalkPlan, on_boundary: Callable[[str], None]) -> Iterator[WalkedEntry]:
        del plan
        seen.append("called")
        on_boundary(f"{root.os_path}/mnt")
        return iter(())

    result = take_snapshot(_request(), ports=replace(harness.ports(), walk_files=walk))

    assert seen == ["called"]
    assert [notice.code for notice in result.notices] == [NoticeCode.MOUNTS_SKIPPED]


@pytest.mark.os_agnostic
def test_on_a_windows_root_mounts_skipped_also_names_reparse_points() -> None:
    harness = Harness(boundaries=("vol", "junction"), windows_roots=True)

    result = take_snapshot(_request(), ports=harness.ports())

    assert [notice.code for notice in result.notices] == [NoticeCode.MOUNTS_SKIPPED]
    assert result.notices[0].message == (
        "2 directories lie on another filesystem or are Windows reparse points (a mounted volume, a "
        "junction) and were not descended into: /opt/tree/vol, /opt/tree/junction; give each as its own "
        "--path root to include it"
    )


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "errors", [(None, "PermissionError"), ("PermissionError", None)], ids=["good-first", "error-first"]
)
def test_the_counts_of_a_name_listed_twice_are_those_of_the_store(
    tmp_path: Path, errors: tuple[str | None, str | None]
) -> None:
    """A folder that changes while it is read can list a name twice; the store keeps one row of it."""

    def listed_twice(
        root: RootInfo,
        *,
        plan: WalkPlan,
        on_boundary: Callable[[str], None] = ignore_boundary,
        on_self_path: Callable[[str, str], None] = ignore_self_path,
    ) -> Iterator[WalkedEntry]:
        del plan, on_boundary, on_self_path
        for error in errors:
            record = FileRecord(rel_path="x", kind=EntryKind.FILE, error=error)
            yield WalkedEntry(os_path=f"{root.os_path}/x", record=record, device=None)

    output = tmp_path / "s.sdsnap"
    ports = replace(Harness().ports(), walk_files=listed_twice, create_snapshot=create_snapshot)

    result = take_snapshot(replace(_request(), output=output), ports=ports)

    with open_snapshot(output) as reader:
        (stored,) = reader.roots()
        records = [record for _, record in reader.files()]
    assert [(summary.entries, summary.errors) for summary in result.roots] == [(stored.entries, stored.errors)]
    assert (stored.entries, stored.errors, [record.error for record in records]) == (1, 0, [None])
    assert NoticeCode.ENTRY_ERRORS not in [notice.code for notice in result.notices]
