"""The ``take_snapshot`` use case: describe the roots, walk them, read their content, store it.

The walk is consumed lazily. File content is read on a thread pool, with at most
``2 * hash_workers`` entries submitted and not yet collected, and collected entries are written
in batches that end at ``batch_rows`` entries or :data:`BATCH_TEXT_MAX_BYTES` of kept text,
whichever comes first. Memory therefore stays bounded whatever the size of the tree: a batch
holds at most ``batch_rows`` records and their kept text, each kept text below
``keep_text_under``.

Any exception, ``KeyboardInterrupt`` included, stops the workers from taking another file,
cancels what is queued, discards the partial store and propagates. A file a worker is already
reading is read to its end first.

Example:
    >>> batch = RecordBatch(max_rows=2)
    >>> from sysdelta.domain.enums import EntryKind
    >>> from sysdelta.domain.records import FileRecord
    >>> batch.add(FileRecord(rel_path="a", kind=EntryKind.FILE))
    False
    >>> batch.add(FileRecord(rel_path="b", kind=EntryKind.FILE))
    True
    >>> [record.rel_path for record in batch.take()]
    ['a', 'b']
"""

from __future__ import annotations

import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from ..domain.enums import NoticeCode
from ..domain.errors import DuplicateRootLabelError
from ..domain.paths import absolute_key
from ..domain.records import SnapshotMeta, SnapshotOptions
from .models import ContentPlan, Notice, RootSummary, SnapshotResult, WalkPlan

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from concurrent.futures import Future

    from ..domain.records import FileRecord, RootInfo
    from .models import SnapshotRequest
    from .ports import CreateSnapshot, DescribeRoot, ReadContent, SnapshotSink, WalkFiles

#: The most kept text, in UTF-8 bytes, one batch collects before it is written. With
#: ``keep_text_under`` up to 16 MiB, ``batch_rows`` such files would otherwise sit in memory.
BATCH_TEXT_MAX_BYTES: Final = 64 * 1024 * 1024

_LINUX_ATIME_POLICY: Final = "o_noatime_where_permitted"
_OTHER_ATIME_POLICY: Final = "not_guaranteed"
_SIGNATURES_MESSAGE: Final = "signature status is not available from this source yet; it is recorded as not comparable"


@dataclass(frozen=True, slots=True, kw_only=True)
class SnapshotPorts:
    """The adapters ``take_snapshot`` works through.

    Attributes:
        describe_root: Describes one root.
        walk_files: Walks one root.
        read_content: Reads the content fields of one regular file.
        create_snapshot: Starts the snapshot store.
        host_facts: Returns ``(host, os, os_release)`` of the machine taking the snapshot.
    """

    describe_root: DescribeRoot
    walk_files: WalkFiles
    read_content: ReadContent
    create_snapshot: CreateSnapshot
    host_facts: Callable[[], tuple[str, str, str]]


def _text_bytes(text: str | None) -> int:
    """The UTF-8 size of ``text``; 0 for None."""
    if text is None:
        return 0
    if text.isascii():
        return len(text)
    return len(text.encode("utf-8", "surrogatepass"))


class RecordBatch:
    """Collects records until ``max_rows`` of them or ``max_text_bytes`` of kept text.

    Example:
        >>> from sysdelta.domain.enums import EntryKind
        >>> from sysdelta.domain.records import FileRecord
        >>> batch = RecordBatch(max_rows=10, max_text_bytes=4)
        >>> batch.add(FileRecord(rel_path="t", kind=EntryKind.FILE, text_content="abcd"))
        True
    """

    def __init__(self, *, max_rows: int, max_text_bytes: int = BATCH_TEXT_MAX_BYTES) -> None:
        """Start an empty batch.

        Args:
            max_rows: The batch is full at this many records.
            max_text_bytes: The batch is full once its kept text reaches this many UTF-8 bytes.
        """
        self._max_rows = max_rows
        self._max_text_bytes = max_text_bytes
        self._records: list[FileRecord] = []
        self._text_bytes = 0

    def __len__(self) -> int:
        """How many records the batch holds."""
        return len(self._records)

    def add(self, record: FileRecord) -> bool:
        """Add ``record``; True when the batch is now full and must be written.

        Args:
            record: The record to collect.

        Returns:
            Whether the batch reached its row count or its text budget.
        """
        self._records.append(record)
        self._text_bytes += _text_bytes(record.text_content)
        return len(self._records) >= self._max_rows or self._text_bytes >= self._max_text_bytes

    def take(self) -> tuple[FileRecord, ...]:
        """Return the collected records and empty the batch.

        Returns:
            The records in the order they were added.
        """
        records = tuple(self._records)
        self._records = []
        self._text_bytes = 0
        return records


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _describe_roots(request: SnapshotRequest, ports: SnapshotPorts) -> tuple[RootInfo, ...]:
    """Describe every requested root; refuse two roots with one label."""
    infos: list[RootInfo] = []
    seen: set[str] = set()
    for root in request.roots:
        info = ports.describe_root(
            root.path, label=root.label, source_kind=root.source_kind, ignore_case=request.ignore_case
        )
        if info.label in seen:
            msg = f"duplicate root label {info.label!r}: give each root its own label"
            raise DuplicateRootLabelError(msg)
        seen.add(info.label)
        infos.append(info)
    return tuple(infos)


def _self_paths(request: SnapshotRequest, sink: SnapshotSink) -> tuple[str, str]:
    """The files this run writes: the output and the sink's own partial file."""
    return (str(request.output), str(sink.partial_path))


def _is_inside(path: str, root: RootInfo) -> bool:
    """Whether ``path`` lies below ``root``, compared with the root's case sensitivity."""
    root_key = absolute_key(root.os_path, case_insensitive=root.case_insensitive)
    path_key = absolute_key(path, case_insensitive=root.case_insensitive)
    return root_key == "/" or path_key.startswith(root_key + "/")


class _RootWalker:
    """Walks the roots of one run into the sink, reading content on the executor."""

    def __init__(self, request: SnapshotRequest, ports: SnapshotPorts, *, sink: SnapshotSink) -> None:
        self._request = request
        self._ports = ports
        self._sink = sink
        self._stop = threading.Event()
        self._window = 2 * request.hash_workers
        self._content_plan = ContentPlan(
            algorithm=request.hash_algorithm,
            max_hash_size=request.max_hash_size,
            keep_text_under=request.keep_text_under,
            chunk_bytes=request.read_chunk_bytes,
        )

    def stop(self) -> None:
        """Make every worker skip the files it has not started yet."""
        self._stop.set()

    def _read(self, os_path: str, record: FileRecord) -> FileRecord:
        if self._stop.is_set():
            return record
        return self._ports.read_content(os_path, record, plan=self._content_plan)

    def _walk_plan(self, info: RootInfo) -> WalkPlan:
        skip_keys = frozenset(
            absolute_key(path, case_insensitive=info.case_insensitive)
            for path in _self_paths(self._request, self._sink)
        )
        return WalkPlan(
            excludes=self._request.excludes, skip_keys=skip_keys, one_file_system=self._request.one_file_system
        )

    def walk(self, info: RootInfo, *, executor: ThreadPoolExecutor) -> RootSummary:
        """Store ``info`` and every entry of its walk; return its counters."""
        root_id = self._sink.add_root(info)
        writer = _BatchWriter(self._sink, root_id=root_id, max_rows=self._request.batch_rows)
        pending: deque[Future[FileRecord]] = deque()
        for os_path, record in self._ports.walk_files(info, plan=self._walk_plan(info)):
            pending.append(executor.submit(self._read, os_path, record))
            if len(pending) >= self._window:
                writer.add(pending.popleft().result())
        while pending:
            writer.add(pending.popleft().result())
        writer.flush()
        return RootSummary(info=info, entries=writer.entries, errors=writer.errors)


class _BatchWriter:
    """Writes the records of one root in batches and counts them."""

    def __init__(self, sink: SnapshotSink, *, root_id: int, max_rows: int) -> None:
        self._sink = sink
        self._root_id = root_id
        self._batch = RecordBatch(max_rows=max_rows)
        self.entries = 0
        self.errors = 0

    def add(self, record: FileRecord) -> None:
        self.entries += 1
        if record.error is not None:
            self.errors += 1
        if self._batch.add(record):
            self.flush()

    def flush(self) -> None:
        if len(self._batch):
            self._sink.add_files(self._root_id, self._batch.take())


def _notices(request: SnapshotRequest, summaries: Sequence[RootSummary]) -> tuple[Notice, ...]:
    """The run's warnings, in the pinned order."""
    notices: list[Notice] = []
    output = str(request.output)
    container = next((summary.info for summary in summaries if _is_inside(output, summary.info)), None)
    if container is not None:
        notices.append(
            Notice(
                code=NoticeCode.OUTPUT_INSIDE_ROOT,
                message=(
                    f"output {output} is inside scanned root {container.os_path}; writing it changes the "
                    "examined disk. Write to a location outside the scanned roots for a clean snapshot."
                ),
            )
        )
    if request.signatures:
        notices.append(Notice(code=NoticeCode.SIGNATURES_UNAVAILABLE, message=_SIGNATURES_MESSAGE))
    errors = sum(summary.errors for summary in summaries)
    if errors:
        notices.append(
            Notice(code=NoticeCode.ENTRY_ERRORS, message=f"{errors} entries could not be read; see the error column")
        )
    return tuple(notices)


def _options(request: SnapshotRequest) -> SnapshotOptions:
    return SnapshotOptions(
        max_hash_size=request.max_hash_size,
        keep_text_under=request.keep_text_under,
        one_file_system=request.one_file_system,
        signatures=request.signatures,
        excludes=request.excludes,
        system=request.system,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class _RunFacts:
    """What the metadata records about the machine and the start of the run."""

    host: str
    os: str
    os_release: str
    started_utc: str


def _meta(request: SnapshotRequest, facts: _RunFacts, *, sink: SnapshotSink, finished_utc: str) -> SnapshotMeta:
    atime_policy = _LINUX_ATIME_POLICY if facts.os.startswith("linux") else _OTHER_ATIME_POLICY
    return SnapshotMeta(
        tool_version=request.tool_version,
        host=facts.host,
        os=facts.os,
        os_release=facts.os_release,
        started_utc=facts.started_utc,
        finished_utc=finished_utc,
        hash_algorithm=request.hash_algorithm,
        options=_options(request),
        self_paths=_self_paths(request, sink),
        atime_policy=atime_policy,
    )


def _walk_all(walker: _RootWalker, infos: Sequence[RootInfo], *, workers: int) -> tuple[RootSummary, ...]:
    """Walk every root; on any exception stop the workers and cancel what is queued."""
    executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="sysdelta-read")
    try:
        summaries = tuple(walker.walk(info, executor=executor) for info in infos)
    except BaseException:
        walker.stop()
        executor.shutdown(wait=True, cancel_futures=True)
        raise
    executor.shutdown(wait=True)
    return summaries


def take_snapshot(request: SnapshotRequest, *, ports: SnapshotPorts) -> SnapshotResult:
    """Take one snapshot of ``request.roots`` into ``request.output``.

    Args:
        request: The output, roots, options and engine settings; every path already absolute.
        ports: The adapters the run works through.

    Returns:
        The output, a summary per root, the timestamps and the warnings.

    Raises:
        DuplicateRootLabelError: Two roots have the same label; no file was created.
        OutputExistsError: The output exists and ``request.force`` is not set; nothing was walked.
        StoreAccessError: The store cannot be created or written.

    Example:
        >>> from pathlib import PurePosixPath
        >>> from sysdelta.application.models import RootRequest, SnapshotRequest
        >>> from sysdelta.domain.errors import DuplicateRootLabelError
        >>> request = SnapshotRequest(
        ...     output=PurePosixPath("/opt/out.sdsnap"),
        ...     roots=(RootRequest(path="/opt/a", label="x"), RootRequest(path="/opt/b", label="x")),
        ...     tool_version="1",
        ... )
        >>> def describe(path, *, label, source_kind, ignore_case):
        ...     from sysdelta.domain.records import RootInfo
        ...     return RootInfo(label=label, source_kind=source_kind, os_path=path, fs_type=None,
        ...                     case_insensitive=False, capabilities=frozenset())
        >>> ports = SnapshotPorts(describe_root=describe, walk_files=None, read_content=None,
        ...                       create_snapshot=None, host_facts=None)
        >>> try:
        ...     take_snapshot(request, ports=ports)
        ... except DuplicateRootLabelError as exc:
        ...     print(exc)
        duplicate root label 'x': give each root its own label
    """
    infos = _describe_roots(request, ports)
    host, os_name, os_release = ports.host_facts()
    facts = _RunFacts(host=host, os=os_name, os_release=os_release, started_utc=_utc_now())
    sink = ports.create_snapshot(request.output, force=request.force)
    try:
        walker = _RootWalker(request, ports, sink=sink)
        summaries = _walk_all(walker, infos, workers=request.hash_workers)
        notices = _notices(request, summaries)
        finished_utc = _utc_now()
        sink.finish(_meta(request, facts, sink=sink, finished_utc=finished_utc))
    except BaseException:
        sink.abort()
        raise
    return SnapshotResult(
        output=request.output,
        roots=summaries,
        hash_algorithm=request.hash_algorithm,
        started_utc=facts.started_utc,
        finished_utc=finished_utc,
        notices=notices,
    )


__all__ = ["BATCH_TEXT_MAX_BYTES", "RecordBatch", "SnapshotPorts", "take_snapshot"]
