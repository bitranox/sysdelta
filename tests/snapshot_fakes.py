"""Fakes behind the ports of ``take_snapshot`` that record what the use case does with them."""

from __future__ import annotations

import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

from fs_walk_helpers import ignore_boundary, ignore_own_entry, ignore_self_path

from sysdelta.application.models import ContentPlan, RootCounts, RootRequest, SnapshotRequest, WalkedEntry, WalkPlan
from sysdelta.application.snapshot import SnapshotPorts
from sysdelta.domain.enums import Capability, EntryKind, SourceKind
from sysdelta.domain.records import FileRecord, OwnEntry, RootInfo, SnapshotMeta
from sysdelta.domain.registry import RegistryKeyFailure, RegistryKeyRecord

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence
    from contextlib import AbstractContextManager

    from sysdelta.application.models import Notice, RegistryRequest
    from sysdelta.application.ports import RegistryReading, SnapshotSink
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
                entries=len(self.by_root[root_id])
                + sum(len(items) for owner, items in self.registry if owner == root_id),
                errors=sum(record.error is not None for record in self.by_root[root_id])
                + sum(
                    isinstance(item, RegistryKeyFailure)
                    or (isinstance(item, RegistryKeyRecord) and item.error is not None)
                    for owner, items in self.registry
                    if owner == root_id
                    for item in items
                ),
            )
            for root_id in range(1, len(self.roots) + 1)
        }

    def abort(self) -> None:
        self.aborted = True


@dataclass
class FakeReading:
    """An open registry of given items by root label."""

    items: dict[str, list[RegistryItem]] = field(default_factory=dict[str, "list[RegistryItem]"])
    notices: tuple[Notice, ...] = ()
    source_kind: SourceKind = SourceKind.HIVE

    @property
    def roots(self) -> tuple[RootInfo, ...]:
        return tuple(
            RootInfo(
                label=label,
                source_kind=self.source_kind,
                os_path=label,
                fs_type=None,
                case_insensitive=True,
                capabilities=frozenset(),
            )
            for label in self.items
        )

    def walk(self, root: RootInfo) -> Iterator[RegistryItem]:
        yield from self.items[root.label]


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

    #: The registry a request with one gets.
    reading: RegistryReading = field(default_factory=FakeReading)
    #: The steps of the run in their order.
    events: list[str] = field(default_factory=list[str])
    registry_asked: list[RegistryRequest] = field(default_factory=list["RegistryRequest"])

    def open_registry(self, request: RegistryRequest) -> AbstractContextManager[RegistryReading]:
        self.registry_asked.append(request)
        return nullcontext(self.reading)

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
        self.events.append("walk")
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
        self.events.append("create")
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
            open_registry=self.open_registry,
        )


def snapshot_request(*roots: RootRequest, **options: object) -> SnapshotRequest:
    root_requests = roots or (RootRequest(path="/opt/tree"),)
    base = SnapshotRequest(output=cast("Path", PurePosixPath(OUTPUT)), roots=root_requests, tool_version="9.9.9")
    return replace(base, **options)
