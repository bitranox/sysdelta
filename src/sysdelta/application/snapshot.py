"""The ``take_snapshot`` use case: describe the roots, walk them, read their content, store it.

The walk is consumed lazily. File content is read on a thread pool, with at most
``2 * hash_workers`` entries submitted and not yet collected, and no more of them than may keep
:data:`IN_FLIGHT_TEXT_MAX_BYTES` of text together (see :class:`ReadWindow`). Collected entries
are written in batches that end at ``batch_rows`` entries or :data:`BATCH_TEXT_MAX_BYTES` of
kept text, whichever comes first. Memory therefore stays bounded whatever the size of the tree
and the number of workers: the reads in flight may keep at most 64 MiB of text together, and a
batch is written once its kept text reaches 64 MiB, so it holds less than 64 MiB plus the one
text that closed it (each kept text is below ``keep_text_under``, at most 16 MiB).

Any exception, ``KeyboardInterrupt`` included, stops the workers from taking another file,
cancels what is queued, discards the partial store and propagates. A file a worker is already
reading is given up after the chunk in progress: the reader is made with the run's stop check
(:class:`~sysdelta.application.ports.MakeReadContent`), so the run waits for at most one more
chunk per worker, not for every file in flight to be read to its end.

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

import inspect
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final, Generic, TypeVar

from ..domain.enums import Capability, NoticeCode
from ..domain.errors import DuplicateRootLabelError
from ..domain.paths import safe_text
from ..domain.records import SnapshotMeta, SnapshotOptions
from .models import ContentPlan, Notice, RootSummary, SnapshotResult, WalkPlan
from .ports import WALK_REPORT_KEYWORDS
from .registry import store_registry
from .tally import PathTally

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence
    from concurrent.futures import Future
    from contextlib import AbstractContextManager

    from ..domain.records import FileRecord, OwnEntry, RootInfo
    from ..domain.registry import RegistryItem
    from .models import RootCounts, SnapshotRequest, WalkedEntry
    from .ports import (
        CreateSnapshot,
        DescribeRoot,
        IsInsideRoot,
        MakeReadContent,
        OpenRegistry,
        RegistryReading,
        SnapshotSink,
        WalkFiles,
    )

    #: A callback of one of the optional report keywords of a walker.
    _Report = Callable[[str], None] | Callable[[str, str], None] | Callable[[OwnEntry], None]

#: A batch is written once its kept text reaches this many UTF-8 bytes, so it holds less than
#: this plus one kept text. With ``keep_text_under`` up to 16 MiB, ``batch_rows`` such files
#: would otherwise sit in memory.
BATCH_TEXT_MAX_BYTES: Final = 64 * 1024 * 1024

#: The most kept text, in bytes, the files submitted for reading and not yet collected may hold
#: together. Each worker's file may keep up to ``keep_text_under`` bytes, so without this bound
#: the text held in flight would grow with ``hash_workers``.
IN_FLIGHT_TEXT_MAX_BYTES: Final = BATCH_TEXT_MAX_BYTES

_LINUX_ATIME_POLICY: Final = "o_noatime_where_permitted"
_OTHER_ATIME_POLICY: Final = "not_guaranteed"
_SIGNATURES_MESSAGE: Final = "signature status is not available from this source yet; it is recorded as not comparable"


@dataclass(frozen=True, slots=True, kw_only=True)
class SnapshotPorts:
    """The adapters ``take_snapshot`` works through.

    Attributes:
        describe_root: Describes one root.
        walk_files: Walks one root.
        content_reader: Makes the reader of the content fields of one regular file, given the
            run's stop check, which the reader asks while it reads.
        create_snapshot: Starts the snapshot store.
        host_facts: Returns ``(host, os, os_release)`` of the machine taking the snapshot.
        is_inside_root: Tells whether the output's real location lies inside a root.
        open_registry: Opens the registry a request names.
    """

    describe_root: DescribeRoot
    walk_files: WalkFiles
    content_reader: MakeReadContent
    create_snapshot: CreateSnapshot
    host_facts: Callable[[], tuple[str, str, str]]
    is_inside_root: IsInsideRoot
    open_registry: OpenRegistry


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


_T = TypeVar("_T")


class ReadWindow(Generic[_T]):
    """The reads submitted and not yet collected, bounded by count and by keepable text.

    Each entry carries the text it may keep: its size when the run keeps text of files that
    small, else 0. A new entry waits until the window has room for it on both bounds; an empty
    window always takes one entry.

    Example:
        >>> window = ReadWindow(max_entries=4, max_text_bytes=10)
        >>> window.add("a", text_bytes=6)
        >>> window.needs_room(text_bytes=6), window.needs_room(text_bytes=4)
        (True, False)
        >>> window.collect(), len(window)
        ('a', 0)
    """

    def __init__(self, *, max_entries: int, max_text_bytes: int = IN_FLIGHT_TEXT_MAX_BYTES) -> None:
        """Start an empty window.

        Args:
            max_entries: The most entries the window holds.
            max_text_bytes: The most keepable text its entries may hold together.
        """
        self._max_entries = max_entries
        self._max_text_bytes = max_text_bytes
        self._entries: deque[tuple[_T, int]] = deque()
        self._text_bytes = 0

    def __len__(self) -> int:
        """How many entries the window holds."""
        return len(self._entries)

    def needs_room(self, *, text_bytes: int) -> bool:
        """Whether the oldest entry must be collected before one of ``text_bytes`` is added.

        Args:
            text_bytes: The keepable text of the entry about to be added.

        Returns:
            True when the window is not empty and is full on either bound.
        """
        if not self._entries:
            return False
        return len(self._entries) >= self._max_entries or self._text_bytes + text_bytes > self._max_text_bytes

    def add(self, entry: _T, *, text_bytes: int) -> None:
        """Add ``entry`` holding up to ``text_bytes`` of keepable text.

        Args:
            entry: What to collect later, in order.
            text_bytes: The keepable text it may hold.
        """
        self._entries.append((entry, text_bytes))
        self._text_bytes += text_bytes

    def collect(self) -> _T:
        """Remove and return the oldest entry.

        Returns:
            The entry added first among those still held.
        """
        entry, text_bytes = self._entries.popleft()
        self._text_bytes -= text_bytes
        return entry


def _boundary_notice(tally: PathTally, *, windows: bool) -> Notice:
    """The ``MOUNTS_SKIPPED`` notice: how many directories, the first few of them.

    On a run with a Windows root (*windows*) the walker also reports the reparse-point
    directories it does not enter (a volume mounted into a folder, a junction), so the reason
    names both.
    """
    one = tally.count == 1
    subject = "1 directory lies" if one else f"{tally.count} directories lie"
    named = ", ".join(tally.examples)
    rest = tally.count - len(tally.examples)
    more = f" and {rest} more" if rest else ""
    if not windows:
        message = (
            f"{subject} on another filesystem and were not descended into: {named}{more}; "
            "give each filesystem as its own --path root to include it"
        )
    else:
        reparse = "is a Windows reparse point" if one else "are Windows reparse points"
        verb = "was" if one else "were"
        message = (
            f"{subject} on another filesystem or {reparse} (a mounted volume, a junction) and {verb} "
            f"not descended into: {named}{more}; give each as its own --path root to include it"
        )
    return Notice(code=NoticeCode.MOUNTS_SKIPPED, message=message)


@dataclass(frozen=True, slots=True, kw_only=True)
class _LeftoverSearch:
    """What a look for leftover partial files of the output found.

    Attributes:
        found: The partial files of other runs, counted, the first few by path.
        error: The class name of the ``OSError`` that ended the look early, or None.
    """

    found: PathTally
    error: str | None = None


def _search_leftovers(sink: SnapshotSink) -> _LeftoverSearch:
    """Count the other partial files of the output; an ``OSError`` ends the look, not the run.

    The snapshot is complete at this point, so a directory that cannot be listed (one the user
    may write to but not read) costs only the notice its error is named in.
    """
    found = PathTally()
    try:
        for path in sink.leftover_partials():
            found.add(str(path))
    except OSError as exc:
        return _LeftoverSearch(found=found, error=type(exc).__name__)
    return _LeftoverSearch(found=found)


def _leftover_notice(output: str, search: _LeftoverSearch) -> Notice | None:
    """The ``LEFTOVER_PARTIALS`` notice, or None when nothing was found and nothing failed."""
    found = search.found
    stopped = f"({search.error})" if search.error is not None else ""
    if not found.count:
        if not stopped:
            return None
        message = (
            f"the directory of output {safe_text(output)} could not be searched for partial files that "
            f"earlier runs left {stopped}"
        )
        return Notice(code=NoticeCode.LEFTOVER_PARTIALS, message=message)
    named = ", ".join(found.examples)
    rest = found.count - len(found.examples)
    more = f" and {rest} more" if rest else ""
    if found.count == 1:
        head = "1 partial file of this output lies beside it, left by a run that stopped"
        tail = "sysdelta never deletes it, remove it if no run is writing it"
    else:
        head = f"{found.count} partial files of this output lie beside it, left by runs that stopped"
        tail = "sysdelta never deletes them, remove each one no run is writing"
    message = f"{head} or written by a run still in progress: {named}{more}; {tail}"
    if stopped:
        message += f"; the directory could not be searched to the end {stopped}"
    return Notice(code=NoticeCode.LEFTOVER_PARTIALS, message=message)


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _describe_roots(request: SnapshotRequest, ports: SnapshotPorts) -> tuple[RootInfo, ...]:
    """Describe every requested file root; refuse two roots with one label."""
    infos = tuple(
        ports.describe_root(root.path, label=root.label, source_kind=root.source_kind, ignore_case=request.ignore_case)
        for root in request.roots
    )
    _refuse_shared_labels(infos)
    return infos


def _refuse_shared_labels(infos: Sequence[RootInfo]) -> None:
    seen: set[str] = set()
    for info in infos:
        if info.label in seen:
            msg = f"duplicate root label {info.label!r}: give each root its own label"
            raise DuplicateRootLabelError(msg)
        seen.add(info.label)


class _NoRegistry:
    """The registry of a run that reads none."""

    roots: tuple[RootInfo, ...] = ()
    notices: tuple[Notice, ...] = ()

    def walk(self, root: RootInfo) -> Iterator[RegistryItem]:
        """No root to walk."""
        del root
        return iter(())


def _open_registry(request: SnapshotRequest, ports: SnapshotPorts) -> AbstractContextManager[RegistryReading]:
    if request.registry is None:
        return nullcontext(_NoRegistry())
    return ports.open_registry(request.registry)


def _self_paths(request: SnapshotRequest, sink: SnapshotSink) -> tuple[str, str]:
    """The files this run writes: the output and the sink's own partial file."""
    return (str(request.output), str(sink.partial_path))


class _OutputSpellings:
    """The other paths the walks spelled the output as, in the order first seen, each once.

    They are kept in ``SnapshotMeta.self_paths``, by which a ``diff`` knows the output where no walk
    recorded it as an own entry (:class:`~sysdelta.domain.records.OwnEntry`). An output given
    through a link into a root is listed under the root's spelling as well. Only the output is
    kept, not its partial file: one spelling per directory listing that holds the output, so the
    list stays as short as the number of ways a root reaches it.
    """

    def __init__(self, output: str) -> None:
        self._output = output
        self._seen: dict[str, None] = {}

    def add(self, skip_path: str, spelled: str) -> None:
        """Keep *spelled* when *skip_path* is the output and the text differs from it."""
        if skip_path == self._output and spelled != self._output:
            self._seen.setdefault(spelled)

    @property
    def paths(self) -> tuple[str, ...]:
        """The kept spellings, in the order first seen."""
        return tuple(self._seen)


class _RootWalker:
    """Walks the roots of one run into the sink, reading content on the executor."""

    def __init__(self, request: SnapshotRequest, ports: SnapshotPorts, *, sink: SnapshotSink) -> None:
        self._request = request
        self._ports = ports
        self._sink = sink
        self._stop = threading.Event()
        self.boundaries = PathTally()
        self.output_spellings = _OutputSpellings(str(request.output))
        self._window = 2 * request.hash_workers
        self._read_content = ports.content_reader(should_stop=self._stop.is_set)
        self._content_plan = ContentPlan(
            algorithm=request.hash_algorithm,
            max_hash_size=request.max_hash_size,
            keep_text_under=request.keep_text_under,
            chunk_bytes=request.read_chunk_bytes,
        )

    def stop(self) -> None:
        """Make every worker skip the files it has not started yet and give up the one it reads."""
        self._stop.set()

    def _read(self, entry: WalkedEntry) -> FileRecord:
        if self._stop.is_set():
            return entry.record
        return self._read_content(entry, plan=self._content_plan)

    def _keepable_text(self, record: FileRecord) -> int:
        """The text ``record`` may keep once read: :meth:`ContentPlan.kept_text_limit`, else 0.

        It is the same limit the reader keeps to (the walked size, for a file under
        ``keep_text_under``), so the reads in flight cannot hold more text than the window
        reserved. A file over ``max_hash_size`` is counted too: the reader keeps its text all the
        same. A file that turns out not to be UTF-8 keeps nothing; reserving too much only reads
        fewer files ahead, reserving too little would break the bound. An entry the reader passes
        through unread (:attr:`FileRecord.has_content_to_read` is False: a directory, a link, an
        error row) reserves 0, though it has no size: reserving ``keep_text_under - 1`` for it
        would let four of them fill the budget and stop the reads running in parallel.
        """
        if not record.has_content_to_read:
            return 0
        limit = self._content_plan.kept_text_limit(record.size)
        return 0 if limit is None else limit

    def _walk_plan(self) -> WalkPlan:
        return WalkPlan(
            excludes=self._request.excludes,
            skip_paths=_self_paths(self._request, self._sink),
            one_file_system=self._request.one_file_system,
        )

    def walk(self, info: RootInfo, *, executor: ThreadPoolExecutor) -> int:
        """Store ``info`` and every entry of its walk; return its counters."""
        root_id = self._sink.add_root(info)
        writer = _BatchWriter(self._sink, root_id=root_id, max_rows=self._request.batch_rows)
        pending: ReadWindow[Future[FileRecord]] = ReadWindow(max_entries=self._window)
        # A walk reports the output's folder and the output, so this holds a handful of names.
        own_entries: list[OwnEntry] = []
        reports = _declared_reports(
            self._ports.walk_files,
            on_boundary=self.boundaries.add,
            on_self_path=self.output_spellings.add,
            on_own_entry=own_entries.append,
        )
        walked = self._ports.walk_files(info, plan=self._walk_plan(), **reports)
        for entry in walked:
            text_bytes = self._keepable_text(entry.record)
            while pending.needs_room(text_bytes=text_bytes):
                writer.add(_collect(pending))
            pending.add(executor.submit(self._read, entry), text_bytes=text_bytes)
        while len(pending):
            writer.add(_collect(pending))
        writer.flush()
        if own_entries:
            self._sink.add_own_entries(root_id, tuple(dict.fromkeys(own_entries)))
        return root_id


def _declared_reports(
    walk: WalkFiles,
    *,
    on_boundary: Callable[[str], None],
    on_self_path: Callable[[str, str], None],
    on_own_entry: Callable[[OwnEntry], None],
) -> dict[str, _Report]:
    """The report callbacks *walk* declares, keyed by keyword, to pass on to it.

    The port pins ``(root, *, plan)``; the report keywords are optional, so a
    walker written to the pinned signature is called without them instead of failing with a
    ``TypeError``. A walker taking ``**kwargs`` gets all; one whose signature cannot be read
    (a builtin) gets none, which is the pinned call.
    """
    offered: dict[str, _Report] = dict(
        zip(WALK_REPORT_KEYWORDS, (on_boundary, on_self_path, on_own_entry), strict=True)
    )
    try:
        parameters = inspect.signature(walk).parameters.values()
    except (TypeError, ValueError):
        return {}
    if any(parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters):
        return offered
    keyword_kinds = {inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD}
    declared = {parameter.name for parameter in parameters if parameter.kind in keyword_kinds}
    return {name: callback for name, callback in offered.items() if name in declared}


def _collect(window: ReadWindow[Future[FileRecord]]) -> FileRecord:
    """Wait for the oldest read in ``window`` and return its record."""
    return window.collect().result()


class _BatchWriter:
    """Writes the records of one root in batches."""

    def __init__(self, sink: SnapshotSink, *, root_id: int, max_rows: int) -> None:
        self._sink = sink
        self._root_id = root_id
        self._batch = RecordBatch(max_rows=max_rows)

    def add(self, record: FileRecord) -> None:
        if self._batch.add(record):
            self.flush()

    def flush(self) -> None:
        if len(self._batch):
            self._sink.add_files(self._root_id, self._batch.take())


def _notices(
    request: SnapshotRequest,
    summaries: Sequence[RootSummary],
    *,
    registry: Sequence[Notice],
    boundaries: PathTally,
    leftovers: _LeftoverSearch,
    container: RootInfo | None,
) -> tuple[Notice, ...]:
    """The run's warnings: those of the *registry*, then the pinned order of the files.

    ``LEFTOVER_PARTIALS`` comes after ``OUTPUT_INSIDE_ROOT``. *summaries* are those of the file
    roots, *container* is the scanned root that holds the output, or None.
    """
    notices = list(registry)
    output = str(request.output)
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
    leftover = _leftover_notice(output, leftovers)
    if leftover is not None:
        notices.append(leftover)
    if request.signatures:
        notices.append(Notice(code=NoticeCode.SIGNATURES_UNAVAILABLE, message=_SIGNATURES_MESSAGE))
    if boundaries.count:
        windows = any(Capability.WIN_ATTRIBUTES in summary.info.capabilities for summary in summaries)
        notices.append(_boundary_notice(boundaries, windows=windows))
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


def _meta(
    request: SnapshotRequest,
    facts: _RunFacts,
    *,
    sink: SnapshotSink,
    spellings: Sequence[str],
    finished_utc: str,
) -> SnapshotMeta:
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
        self_paths=(*_self_paths(request, sink), *spellings),
        self_programs=request.programs,
        atime_policy=atime_policy,
    )


def _walk_all(walker: _RootWalker, infos: Sequence[RootInfo], *, workers: int) -> tuple[int, ...]:
    """Walk every root and return their root ids; on any exception stop the workers and cancel what is queued.

    The wait for the workers is short: the stop makes each read in progress end after its chunk.
    """
    executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="sysdelta-read")
    try:
        root_ids = tuple(walker.walk(info, executor=executor) for info in infos)
    except BaseException:
        walker.stop()
        executor.shutdown(wait=True, cancel_futures=True)
        raise
    executor.shutdown(wait=True)
    return root_ids


def _summaries(
    root_ids: Sequence[int], infos: Sequence[RootInfo], counts: Mapping[int, RootCounts]
) -> tuple[RootSummary, ...]:
    return tuple(
        RootSummary(info=info, entries=counts[root_id].entries, errors=counts[root_id].errors)
        for root_id, info in zip(root_ids, infos, strict=True)
    )


def take_snapshot(request: SnapshotRequest, *, ports: SnapshotPorts) -> SnapshotResult:
    """Take one snapshot of ``request.registry`` and ``request.roots`` into ``request.output``.

    Args:
        request: The output, roots, options and engine settings; every path already absolute.
        ports: The adapters the run works through.

    Returns:
        The output, a summary per root, the timestamps and the warnings.

    Raises:
        DuplicateRootLabelError: Two roots have the same label; no file was created.
        RegistrySourceError: The registry cannot be opened; no file was created.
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
        >>> ports = SnapshotPorts(describe_root=describe, walk_files=None, content_reader=None,
        ...                       create_snapshot=None, host_facts=None, is_inside_root=None,
        ...                       open_registry=None)
        >>> try:
        ...     take_snapshot(request, ports=ports)
        ... except DuplicateRootLabelError as exc:
        ...     print(exc)
        duplicate root label 'x': give each root its own label
    """
    infos = _describe_roots(request, ports)
    with ExitStack() as opened:
        reading = opened.enter_context(_open_registry(request, ports))
        hives = tuple(reading.roots)
        _refuse_shared_labels((*hives, *infos))
        host, os_name, os_release = ports.host_facts()
        facts = _RunFacts(host=host, os=os_name, os_release=os_release, started_utc=_utc_now())
        sink = ports.create_snapshot(request.output, force=request.force)
        try:
            hive_ids, hive_notices = store_registry(reading, sink, max_rows=request.batch_rows)
            # Reading the registry can put copies of hives on the disk: gone before the files are walked.
            opened.close()
        except BaseException:
            sink.abort()
            raise
    try:
        walker = _RootWalker(request, ports, sink=sink)
        root_ids = _walk_all(walker, infos, workers=request.hash_workers)
        container = next((info for info in infos if ports.is_inside_root(str(request.output), info)), None)
        leftovers = _search_leftovers(sink)
        finished_utc = _utc_now()
        meta = _meta(request, facts, sink=sink, spellings=walker.output_spellings.paths, finished_utc=finished_utc)
        counts = sink.finish(meta)
    except BaseException:
        sink.abort()
        raise
    summaries = _summaries(root_ids, infos, counts)
    return SnapshotResult(
        output=request.output,
        roots=(*_summaries(hive_ids, hives, counts), *summaries),
        hash_algorithm=request.hash_algorithm,
        started_utc=facts.started_utc,
        finished_utc=finished_utc,
        notices=_notices(
            request,
            summaries,
            registry=hive_notices,
            boundaries=walker.boundaries,
            leftovers=leftovers,
            container=container,
        ),
    )


__all__ = [
    "BATCH_TEXT_MAX_BYTES",
    "IN_FLIGHT_TEXT_MAX_BYTES",
    "ReadWindow",
    "RecordBatch",
    "SnapshotPorts",
    "take_snapshot",
]
