"""Application ports - callable Protocol definitions for adapter functions.

Each Protocol class defines a ``__call__`` method whose signature exactly
matches the corresponding adapter function.  Existing module-level functions
satisfy these protocols automatically via structural subtyping (PEP 544).

System Role:
    Sits between domain and adapters.  Infrastructure types (``Config``)
    are imported under ``TYPE_CHECKING`` only so that
    import-linter layer contracts remain satisfied at runtime.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence
    from contextlib import AbstractContextManager
    from pathlib import Path

    from lib_layered_config import Config

    from ..domain.enums import DeployTarget, Explained, ExportFormat, IncludeGroup, OutputFormat, SourceKind, StoreKind
    from ..domain.procmon import LogEvent, LogProcess, ProcessSeen
    from ..domain.procmon_paths import ChangeRow, RowSubject, Subject
    from ..domain.records import FileRecord, OwnEntry, RootInfo, SnapshotMeta
    from ..domain.registry import RegistryItem
    from .models import (
        Act,
        CauseRow,
        ContentPlan,
        DiffRequest,
        DiffResult,
        DiffRootPaths,
        ExportResult,
        Notice,
        ProcmonHead,
        ProcmonRequest,
        ProcmonResult,
        ProgramTotals,
        RegistryRequest,
        ResultFacts,
        RootCounts,
        RowQuery,
        SnapshotRequest,
        SnapshotResult,
        TracedEvent,
        WalkedEntry,
        WalkPlan,
    )


class SnapshotSink(Protocol):
    """Receives the roots and entries of one snapshot and makes the finished file appear.

    ``partial_path`` is the file the sink writes until ``finish`` puts it in place (unique to
    this run, so the walk can leave it out); ``add_root`` returns the root's number (1, 2, ...
    in call order); ``add_files`` stores a batch of entries of that root; ``add_registry_items``
    stores a batch of what the walk of a registry root yielded, one root after the other; ``add_own_entries``
    stores which names of that root are sysdelta's own, each once; ``finish`` writes the
    metadata, puts the file in place and returns what it holds of each root, by the root number (a
    name listed twice is stored once, so only the sink can count); ``abort`` discards everything
    written so far and may be called twice or after ``finish``. When ``finish`` fails only at
    putting the complete file in place, the file is kept and named in the error, and ``abort`` leaves it.
    ``leftover_partials`` yields the other partial files of the same output found in its
    directory, each a leftover of a run that stopped or the file of a run still writing; it
    removes none and raises ``OSError`` when the directory cannot be listed to the end.
    """

    @property
    def partial_path(self) -> Path: ...

    def leftover_partials(self) -> Iterator[Path]: ...

    def add_root(self, info: RootInfo) -> int: ...

    def add_files(self, root_id: int, records: Sequence[FileRecord]) -> None: ...

    def add_registry_items(self, root_id: int, items: Sequence[RegistryItem]) -> None: ...

    def add_own_entries(self, root_id: int, entries: Sequence[OwnEntry]) -> None: ...

    def finish(self, meta: SnapshotMeta) -> Mapping[int, RootCounts]: ...

    def abort(self) -> None: ...


class RegistryReading(Protocol):
    """The registry a snapshot reads, open: its roots, one walk per root, and what to warn about.

    ``walk`` yields a key, then its values, then everything below it; a key or value that cannot be
    read is an item with an error, never an exception. ``notices`` is complete once every root was walked.
    """

    @property
    def roots(self) -> Sequence[RootInfo]: ...

    @property
    def notices(self) -> Sequence[Notice]: ...

    def walk(self, root: RootInfo) -> Iterator[RegistryItem]: ...


class OpenRegistry(Protocol):
    """Open the registry *request* names; leaving the context removes whatever reading it put on the disk.

    Raises :class:`~sysdelta.domain.errors.RegistrySourceError` when it cannot be read at all.
    """

    def __call__(self, request: RegistryRequest) -> AbstractContextManager[RegistryReading]: ...


class CreateSnapshot(Protocol):
    """Start a snapshot store at ``output`` (an absolute path).

    A directory or another non-regular file at ``output`` is refused always, an existing file
    unless ``force``.
    """

    def __call__(self, output: Path, *, force: bool) -> SnapshotSink: ...


class DescribeRoot(Protocol):
    """Describe the root at ``path``: absolute path, label, case sensitivity, filesystem, capabilities.

    ``label`` None gives the default label; ``ignore_case`` None takes the platform default.
    """

    def __call__(
        self, path: str, *, label: str | None, source_kind: SourceKind, ignore_case: bool | None
    ) -> RootInfo: ...


#: The optional keywords a :class:`WalkFiles` walker may declare to report what it left out.
WALK_REPORT_KEYWORDS: Final = ("on_boundary", "on_self_path", "on_own_entry")


class WalkFiles(Protocol):
    """Yield a :class:`WalkedEntry` for the root and every entry below it the plan keeps.

    A walker may also declare three optional keywords; ``take_snapshot`` passes each one only to
    a walker whose signature names it (see :data:`WALK_REPORT_KEYWORDS`), so a walker written to
    this signature alone reports nothing and works all the same:

    - ``on_boundary(path)``: called with the path of each directory the walk records but does
      not descend into because ``plan.one_file_system`` is set and it lies on another
      filesystem, or because it is a Windows reparse point (a mounted volume, a junction).
    - ``on_self_path(skip_path, spelled)``: called with a path of ``plan.skip_paths`` and the
      path the walk spells it as, each time the walk lists the directory that holds it (matched
      by identity, so a skip path given through a symbolic link is reported with the root's
      spelling).
    - ``on_own_entry(entry)``: called with an :class:`~sysdelta.domain.records.OwnEntry` for each
      directory row that is the folder of the output (matched by identity, entered or not) and for
      the output in it: under the name given, and under the name the directory lists it by where
      that is another one. An entry may be reported more than once.
    """

    def __call__(self, root: RootInfo, *, plan: WalkPlan) -> Iterator[WalkedEntry]: ...


class ReportingWalkFiles(Protocol):
    """A :class:`WalkFiles` walker that declares every optional report keyword, each a no-op by default."""

    def __call__(
        self,
        root: RootInfo,
        *,
        plan: WalkPlan,
        on_boundary: Callable[[str], None] = ...,
        on_self_path: Callable[[str, str], None] = ...,
        on_own_entry: Callable[[OwnEntry], None] = ...,
    ) -> Iterator[WalkedEntry]: ...


class IsInsideRoot(Protocol):
    """Whether the real location of ``path`` (symlinks resolved) lies inside the real location of ``root``.

    Both sides are compared with the root's case sensitivity; every path lies inside a
    filesystem root.
    """

    def __call__(self, path: str, root: RootInfo) -> bool: ...


class ReadContent(Protocol):
    """Return ``entry.record`` with its content fields set from the regular file at ``entry.os_path``.

    Sets ``exe_type``, ``hash_state``, ``content_hash`` and ``text_content`` as ``plan`` says;
    an entry that is not a regular file or already carries an error comes back unchanged, and a
    failed open or read comes back as an error entry instead of raising.
    """

    def __call__(self, entry: WalkedEntry, *, plan: ContentPlan) -> FileRecord: ...


class MakeReadContent(Protocol):
    """Return a :class:`ReadContent` that gives up a read in progress once ``should_stop`` answers True.

    The reader asks ``should_stop`` while it reads, so a stopping run does not wait for every
    file in flight to be read to its end. A read given up that way comes back as an error entry.
    """

    def __call__(self, *, should_stop: Callable[[], bool]) -> ReadContent: ...


class ListSystemRoots(Protocol):
    """Return the paths a whole-system snapshot covers."""

    def __call__(self) -> Sequence[str]: ...


class TakeSnapshot(Protocol):
    """Take one snapshot as ``request`` describes and report how it went."""

    def __call__(self, request: SnapshotRequest) -> SnapshotResult: ...


class DiffSnapshots(Protocol):
    """Compare two snapshots as ``request`` describes, write the diff file and report how it went."""

    def __call__(self, request: DiffRequest) -> DiffResult: ...


class StoreView(Protocol):
    """Read access to one finished store of any kind; ``close`` releases the file.

    ``kind`` is read from the file itself, never from its name. ``rows`` streams the rows
    ``query`` keeps as mappings keyed by the pinned column list of the kind
    (``SNAPSHOT_COLUMNS``, ``DIFF_COLUMNS`` or ``PROCMON_COLUMNS``), in the store's own order; nothing is collected.
    ``result_facts`` gives what a result of ``procmon`` says about its run, None for the other kinds.
    ``close`` also ends every row stream still open.
    """

    @property
    def kind(self) -> StoreKind: ...

    def result_facts(self) -> ResultFacts | None: ...

    def rows(self, query: RowQuery) -> Iterator[Mapping[str, object]]: ...

    def close(self) -> None: ...


class ProcmonView(StoreView, Protocol):
    """Read access to one finished result of ``procmon``.

    ``causes`` streams what ``rows`` does, with the numbers of the change and the program beside each row.
    ``programs`` streams the programs behind the changes visible under *include*, the one with most changes
    first; a change nobody explains counts for no program, whatever was seen at it.
    """

    def causes(self, query: RowQuery) -> Iterator[CauseRow]: ...

    def programs(self, include: frozenset[IncludeGroup]) -> Iterator[ProgramTotals]: ...


class OpenProcmonResult(Protocol):
    """Open a result file as :class:`ProcmonView`; raises what :class:`OpenStore` does."""

    def __call__(self, path: Path) -> ProcmonView: ...


class ScratchOutput(Protocol):
    """Give the path of a result file only this user can read; the file is deleted when the block ends.

    Raises ``StoreAccessError`` when there is no place for it, or when the file could not be deleted.
    """

    def __call__(self) -> AbstractContextManager[Path]: ...


class OpenStore(Protocol):
    """Open the store file at ``path`` (an absolute path) read-only and tell its kind."""

    def __call__(self, path: Path) -> StoreView: ...


class ExportStore(Protocol):
    """Write every row of the store at ``source`` to ``output`` in ``fmt``.

    Both paths are absolute. An output that is ``source`` itself, a directory or another
    non-regular file is refused always, an existing file unless ``force``. The rows are
    streamed in the store's own order, hidden diff rows included; kept text content is never
    written.
    """

    def __call__(self, source: Path, output: Path, *, fmt: ExportFormat, force: bool) -> ExportResult: ...


class GetConfig(Protocol):
    """Load layered configuration with application defaults."""

    def __call__(
        self, *, profile: str | None = ..., start_dir: str | None = ..., dotenv_path: str | None = ...
    ) -> Config: ...


class GetDefaultConfigPath(Protocol):
    """Return the path to the bundled default configuration file."""

    def __call__(self) -> Path: ...


class DeployConfiguration(Protocol):
    """Deploy default configuration to specified target layers."""

    def __call__(
        self,
        *,
        targets: Sequence[DeployTarget],
        force: bool = ...,
        profile: str | None = ...,
        set_permissions: bool | None = ...,
        dir_mode: int | None = ...,
        file_mode: int | None = ...,
        permission_overrides: Mapping[str, object] | None = ...,
    ) -> list[Path]: ...


class DisplayConfig(Protocol):
    """Display the provided configuration in the requested format."""

    def __call__(
        self, config: Config, *, output_format: OutputFormat = ..., section: str | None = ..., profile: str | None = ...
    ) -> None: ...


class InitLogging(Protocol):
    """Initialize lib_log_rich runtime with the provided configuration.

    ``dotenv_path`` is the ``.env`` the configuration was loaded with, or None for the one the
    configuration's provenance names.
    A refused logging setting raises ``InvalidLoggingConfigError`` only after logging has been
    started with its defaults, so the caller never has to start it a second time.
    """

    def __call__(self, config: Config, *, dotenv_path: str | None = None) -> None: ...


class CheckLoggingConfig(Protocol):
    """Refuse ``config``'s logging settings as ``InitLogging`` would, leaving the running runtime alone.

    For a configuration loaded after logging is running; a refused setting raises
    ``InvalidLoggingConfigError`` and logging keeps running with the settings it started with.
    """

    def __call__(self, config: Config) -> None: ...


class LogSource(Protocol):
    """An open Process Monitor log, read one event at a time.

    ``host`` is the name of the computer the log was recorded on, None when the log does not say;
    ``first_time_ns`` is the time of the first event in nanoseconds since 1970, None when no event
    has one. ``items`` yields the file and registry events in the order of the log, and each process
    once, before its first event; it raises ``LogFormatError`` for a log damaged in more than one
    event and ``StoreAccessError`` when the file cannot be read to the end. ``read`` counts the events
    ``items`` came by so far, whatever their class, ``damaged`` those of them that could not be decoded
    and were left out; both start again with a new call of ``items``. ``close`` may be called twice.
    """

    @property
    def host(self) -> str | None: ...

    @property
    def first_time_ns(self) -> int | None: ...

    @property
    def read(self) -> int: ...

    @property
    def damaged(self) -> int: ...

    def items(self) -> Iterator[ProcessSeen | LogEvent]: ...

    def close(self) -> None: ...


class OpenLogs(Protocol):
    """Open the logs of one recording and close them when the block ends, however it ends.

    PML logs come in the order of their first events, CSV logs, whose times are only text, in the order given.
    Raises ``LogSelectionError`` when the logs are of different kinds or one file is given twice,
    ``LogFormatError`` for a log that is none or is damaged, ``StoreAccessError`` for one that cannot be read.
    """

    def __call__(self, paths: Sequence[Path]) -> AbstractContextManager[Sequence[LogSource]]: ...


class Trace(Protocol):
    """Follows files, keys and values through renames, links and deletions, and tells who did what to them.

    ``record`` takes the effects of the events in the order of the log. ``acts_on`` yields what was done to one
    change, given as every name a log can hold it under, that of the change itself first: one act per process,
    operation, effect, ``earlier`` and ``via``, in the order of their first events. What reaches the change over
    two ways counts once. It may be called again for the same change, and ``record`` may follow. A ``record`` or
    a call for another change ends the iteration before it: going on with it raises ``RuntimeError``. Both raise
    ``StoreAccessError`` when the working file cannot be written or read.

    ``take_back_deletion`` takes an event too: the marks that would delete the file are off, so they were no
    deletions. One by ``OPENING`` (Delete On Close) stays. It does nothing for a name that is not deleted or was
    made again since.
    """

    def record(self, event: TracedEvent) -> None: ...

    def take_back_deletion(self, subject: Subject) -> None: ...

    def acts_on(self, subjects: Sequence[RowSubject]) -> Iterator[Act]: ...


class OpenTrace(Protocol):
    """Open an empty :class:`Trace` in a private working file beside *output*.

    The file is deleted when the block ends, however it ends. Raises ``StoreAccessError`` when it cannot be made.
    """

    def __call__(self, output: Path) -> AbstractContextManager[Trace]: ...


class DiffReading(Protocol):
    """An open diff, as far as a Process Monitor log can explain it.

    ``window_ns`` is the time from the start of the old snapshot to the end of the new one, in nanoseconds since
    1970, None when the diff does not say; ``hosts`` names the computers of the old and the new snapshot.
    ``changes`` yields every change in the order of the diff and raises ``StoreFormatError`` for a row that is
    no change.
    """

    @property
    def window_ns(self) -> tuple[int, int] | None: ...

    @property
    def hosts(self) -> tuple[str, str]: ...

    @property
    def roots(self) -> Sequence[DiffRootPaths]: ...

    def changes(self) -> Iterator[ChangeRow]: ...


class OpenChanges(Protocol):
    """Open the diff *path* read-only and close it when the block ends.

    Raises ``StoreFormatError`` when the file is no diff, ``SchemaVersionError`` for a diff of another version
    and ``StoreAccessError`` when it cannot be read.
    """

    def __call__(self, path: Path) -> AbstractContextManager[DiffReading]: ...


class ProcmonSink(Protocol):
    """Takes the result of matching a log with a diff.

    ``add_process`` notes a process; only those that ``add_cause`` names reach the result, because a command line
    can hold a password. ``add_change`` comes before the causes of the change. ``finish`` comes last. All raise
    ``StoreAccessError`` when the file cannot be written. ``leftover_partials`` yields the partial files of the same
    output beside it that are not this sink's, as :class:`SnapshotSink` does; it removes none and raises ``OSError``
    when the folder cannot be listed to the end.
    """

    def leftover_partials(self) -> Iterator[Path]: ...

    def add_process(self, process_id: int, process: LogProcess) -> None: ...

    def add_change(self, change: ChangeRow, explained: Explained) -> None: ...

    def add_cause(self, change_id: int, act: Act) -> None: ...

    def finish(self, head: ProcmonHead) -> None: ...


class WriteProcmon(Protocol):
    """Write the result file of *request* with *fill* and return what that returned.

    The file appears at ``request.output`` when it is complete; when *fill* fails nothing is left and a file that
    was there stays as it was. Raises ``OutputExistsError`` when the output exists and ``request.force`` is not
    set, and ``StoreAccessError`` when it is the diff or a log, under whatever name, or cannot be written; both
    before *fill* is called.
    """

    def __call__(self, request: ProcmonRequest, fill: Callable[[ProcmonSink], ProcmonResult]) -> ProcmonResult: ...


class Progress(Protocol):
    """Told every few seconds how many events were read so far."""

    def __call__(self, events_read: int) -> None: ...


class ExplainChanges(Protocol):
    """Name the programs behind each change of a diff, from the Process Monitor logs of the time between.

    Raises ``LogSelectionError`` for logs that do not go together or a user the diff does not hold, and what
    :class:`OpenChanges`, :class:`OpenLogs`, :class:`LogSource` and :class:`WriteProcmon` raise. *progress* is
    told every few seconds how far the reading of the logs is; None tells nobody.
    """

    def __call__(self, request: ProcmonRequest, *, progress: Progress | None = None) -> ProcmonResult: ...


__all__ = [
    "WALK_REPORT_KEYWORDS",
    "CheckLoggingConfig",
    "CreateSnapshot",
    "DeployConfiguration",
    "DescribeRoot",
    "DiffReading",
    "DiffSnapshots",
    "DisplayConfig",
    "ExplainChanges",
    "ExportStore",
    "GetConfig",
    "GetDefaultConfigPath",
    "InitLogging",
    "IsInsideRoot",
    "ListSystemRoots",
    "LogSource",
    "MakeReadContent",
    "OpenChanges",
    "OpenLogs",
    "OpenProcmonResult",
    "OpenRegistry",
    "OpenStore",
    "OpenTrace",
    "ProcmonSink",
    "ProcmonView",
    "Progress",
    "ReadContent",
    "RegistryReading",
    "ReportingWalkFiles",
    "ScratchOutput",
    "SnapshotSink",
    "StoreView",
    "TakeSnapshot",
    "Trace",
    "WalkFiles",
    "WriteProcmon",
]
