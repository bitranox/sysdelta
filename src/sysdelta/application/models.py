"""Application data: requests, results, plans and the pinned column lists of the stores.

Example:
    >>> SNAPSHOT_COLUMNS[:3]
    ('root', 'path', 'rel_path')
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, NamedTuple

from ..domain.enums import HashAlgorithm, SourceKind

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from ..domain.enums import ChangeEffect, DiffCategory, Explained, ExportFormat, IncludeGroup, NoticeCode, StoreKind
    from ..domain.procmon_paths import Subject
    from ..domain.records import FileRecord, RootInfo

#: The columns of a snapshot row as ``show`` and ``export`` stream them, in this order.
SNAPSHOT_COLUMNS: Final = (
    "root",
    "path",
    "rel_path",
    "kind",
    "size",
    "mode",
    "uid",
    "gid",
    "owner",
    "group",
    "win_attributes",
    "reparse_tag",
    "link_target",
    "file_id",
    "nlink",
    "mtime_ns",
    "ctime_ns",
    "atime_ns",
    "birth_ns",
    "acl_hash",
    "acl_text",
    "exe_type",
    "signature",
    "hash_state",
    "content_hash",
    "error",
    "value_name",
    "value_type",
    "data",
)


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredRoot:
    """One root as a finished snapshot holds it, with its row counters.

    Attributes:
        root_id: The root's number in the store (1, 2, ... in the order it was added).
        info: The root's description.
        entries: How many entries were stored for the root.
        errors: How many of those entries could not be read.
    """

    root_id: int
    info: RootInfo
    entries: int
    errors: int


@dataclass(frozen=True, slots=True, kw_only=True)
class WalkPlan:
    """What a walk of one root leaves out and where it stops.

    Attributes:
        excludes: The user's exclude rules in ``.gitignore`` syntax, applied after the defaults.
        skip_paths: Absolute paths that must produce no row: the snapshot's own output and
            partial file. The walker matches an entry to one by identity, not by spelling: the
            same name (case-folded on a case-insensitive root) in the same directory (same
            device and inode), so a path spelled through a symlink still matches. Any other
            entry produces a row, one named like a partial file of a skip path
            (``<name>.<16 hex>.partial``) included: ``diff`` groups such a row as ``self``.
        one_file_system: Do not descend into a directory on another device than the root.

    Example:
        >>> WalkPlan().one_file_system
        False
    """

    excludes: tuple[str, ...] = ()
    skip_paths: tuple[str, ...] = ()
    one_file_system: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class WalkedEntry:
    """One entry a walk yields: where the OS finds it, its record and the device it lies on.

    The device travels beside the record rather than in it: a snapshot does not store it, it
    only lets the content read check that the file it opens is the one the walk described.

    Attributes:
        os_path: The entry's real path as the operating system spells it.
        record: The entry's record.
        device: The ``st_dev`` the walk read for the entry, None where it read none (an entry
            whose ``lstat`` failed).

    Example:
        >>> from sysdelta.domain.enums import EntryKind
        >>> from sysdelta.domain.records import FileRecord
        >>> entry = WalkedEntry(os_path="/tmp/a", record=FileRecord(rel_path="a", kind=EntryKind.FILE), device=None)
        >>> entry.record.rel_path, entry.device
        ('a', None)
    """

    os_path: str
    record: FileRecord
    device: int | None


#: The largest ``keep_text_under`` a snapshot accepts: it bounds what one entry holds in memory.
KEEP_TEXT_MAX_BYTES: Final = 16 * 1024 * 1024


@dataclass(frozen=True, slots=True, kw_only=True)
class ContentPlan:
    """How the content of each regular file is read.

    Attributes:
        algorithm: The content hash; ``HashAlgorithm.NONE`` records no hash.
        max_hash_size: Files larger than this many bytes are not hashed; None hashes every size.
        keep_text_under: Keep the content of a file smaller than this many bytes as text when it
            is valid UTF-8 without a NUL character; None keeps nothing. At most
            :data:`KEEP_TEXT_MAX_BYTES`.
        chunk_bytes: How many bytes one read takes; at least 1.

    Raises:
        ValueError: ``chunk_bytes`` is below 1. A read of 0 bytes returns nothing, so every file
            would be hashed as if it were empty.

    Example:
        >>> ContentPlan().algorithm.value, ContentPlan().chunk_bytes
        ('sha256', 1048576)
        >>> ContentPlan(chunk_bytes=0)
        Traceback (most recent call last):
        ...
        ValueError: chunk_bytes must be at least 1, got 0
    """

    algorithm: HashAlgorithm = HashAlgorithm.SHA256
    max_hash_size: int | None = None
    keep_text_under: int | None = None
    chunk_bytes: int = 1048576

    def __post_init__(self) -> None:
        if self.chunk_bytes < 1:
            msg = f"chunk_bytes must be at least 1, got {self.chunk_bytes}"
            raise ValueError(msg)

    def kept_text_limit(self, size: int | None) -> int | None:
        """The most bytes of text a file walked at ``size`` bytes may keep; None when it keeps none.

        A file under ``keep_text_under`` keeps at most its walked size. That is what a snapshot
        reserves for the file's text while it is read, so a read that returns more bytes (the file
        grew, or the filesystem reports less than it serves) drops the text instead of passing the
        reservation. A record without a size may keep up to ``keep_text_under - 1`` bytes.

        Args:
            size: The file's size as the walker recorded it, or None when it recorded none.

        Returns:
            The limit in bytes, or None when the plan keeps no text for a file of that size.

        Example:
            >>> plan = ContentPlan(keep_text_under=100)
            >>> plan.kept_text_limit(10), plan.kept_text_limit(100), plan.kept_text_limit(None)
            (10, None, 99)
            >>> ContentPlan().kept_text_limit(10) is None
            True
        """
        if self.keep_text_under is None:
            return None
        if size is None:
            return self.keep_text_under - 1
        return size if size < self.keep_text_under else None


@dataclass(frozen=True, slots=True, kw_only=True)
class Notice:
    """A warning a use case reports beside its result.

    Attributes:
        code: What kind of warning it is.
        message: The text shown to the user.
    """

    code: NoticeCode
    message: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RootRequest:
    """One root a snapshot is asked to cover.

    Attributes:
        path: The root's absolute path.
        label: The label to store it under; None gives the default label.
        source_kind: Where the root's entries come from.

    Example:
        >>> RootRequest(path="/opt/tree").source_kind.value
        'path'
    """

    path: str
    label: str | None = None
    source_kind: SourceKind = SourceKind.PATH


#: Registry data larger than this is stored as its size and hash only, unless configured otherwise.
KEEP_REGISTRY_DATA_MAX_BYTES: Final = 64 * 1024


@dataclass(frozen=True, slots=True, kw_only=True)
class HiveRequest:
    """One hive file and the label its root gets."""

    label: str
    path: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RegistryRequest:
    """Which registry a snapshot reads: the running one, single hive files, or those of a Windows drive.

    Attributes:
        live: Read the registry of the running Windows.
        protected_hives: Read SAM and SECURITY from saved copies, because Windows denies reading them live.
        hives: The hive files to read.
        windows_root: The folder that holds the ``Windows`` folder whose hives to read.
        keep_data_max_bytes: Larger value data is stored as its size and hash only.

    Example:
        >>> RegistryRequest(live=True).keep_data_max_bytes
        65536
    """

    live: bool = False
    protected_hives: bool = False
    hives: tuple[HiveRequest, ...] = ()
    windows_root: str | None = None
    keep_data_max_bytes: int = KEEP_REGISTRY_DATA_MAX_BYTES


@dataclass(frozen=True, slots=True, kw_only=True)
class SnapshotRequest:
    """Everything one snapshot run needs: output, roots, options and engine settings.

    Attributes:
        output: Absolute path of the snapshot file.
        roots: The roots to walk, in the order they are stored.
        tool_version: The version recorded in the snapshot's metadata.
        hash_algorithm: The content hash.
        max_hash_size: Files larger than this many bytes are not hashed; None hashes all.
        keep_text_under: Keep text of files smaller than this many bytes; None keeps none.
        excludes: Exclude rules in ``.gitignore`` syntax, in the order given.
        one_file_system: Do not descend into another device than the root's.
        ignore_case: Treat every root as case-insensitive (True), sensitive (False), or take
            the platform default (None).
        signatures: Record signature status (not available yet; recorded as not comparable).
        system: The roots are the whole system's.
        force: Replace an existing output.
        hash_workers: Threads reading file content.
        batch_rows: The most entries written in one batch.
        read_chunk_bytes: How many bytes one read takes.
        registry: The registry to read, before the files; None reads none. With one, *roots* may be empty.
        programs: Full paths of the programs this run consists of; Windows notes in its registry that they ran.
    """

    output: Path
    roots: tuple[RootRequest, ...]
    tool_version: str
    hash_algorithm: HashAlgorithm = HashAlgorithm.SHA256
    max_hash_size: int | None = None
    keep_text_under: int | None = None
    excludes: tuple[str, ...] = ()
    one_file_system: bool = False
    ignore_case: bool | None = None
    signatures: bool = False
    system: bool = False
    force: bool = False
    hash_workers: int = 4
    batch_rows: int = 1000
    read_chunk_bytes: int = 1048576
    registry: RegistryRequest | None = None
    programs: tuple[str, ...] = ()


class RootCounts(NamedTuple):
    """How many entries of one root a store holds, and how many of them carry an error.

    Example:
        >>> RootCounts(entries=3, errors=1).errors
        1
    """

    entries: int
    errors: int


@dataclass(frozen=True, slots=True, kw_only=True)
class RootSummary:
    """One root of a finished snapshot run with its counters.

    Attributes:
        info: The root's description.
        entries: How many entries were written for it.
        errors: How many of those could not be read.
    """

    info: RootInfo
    entries: int
    errors: int


@dataclass(frozen=True, slots=True, kw_only=True)
class SnapshotResult:
    """What a finished snapshot run reports.

    Attributes:
        output: The snapshot file.
        roots: One summary per root, in request order.
        hash_algorithm: The content hash used.
        started_utc: When the run started, ``YYYY-MM-DDTHH:MM:SS.ffffffZ``.
        finished_utc: When it finished, in the same form.
        notices: The warnings, in the order they were produced.
    """

    output: Path
    roots: tuple[RootSummary, ...]
    hash_algorithm: HashAlgorithm
    started_utc: str
    finished_utc: str
    notices: tuple[Notice, ...]


#: The columns of a diff row as ``show`` and ``export`` stream them, in this order.
DIFF_COLUMNS: Final = (
    "root",
    "path",
    "rel_path",
    "old_rel_path",
    "category",
    "noise",
    "volatile",
    "changed",
    "old_kind",
    "new_kind",
    "old_size",
    "new_size",
    "old_mtime_ns",
    "new_mtime_ns",
    "old_hash",
    "new_hash",
    "value_name",
    "old_value_name",
    "old_type",
    "new_type",
    "old_data",
    "new_data",
)


#: The columns of a row of a ``procmon`` result as ``show`` and ``export`` stream them, in this order.
PROCMON_COLUMNS: Final = (
    "root",
    "path",
    "value_name",
    "category",
    "noise",
    "volatile",
    "explained",
    "process",
    "pid",
    "image_path",
    "user",
    "command_line",
    "operation",
    "effect",
    "events",
    "first_time",
    "last_time",
    "earlier",
    "via",
)


@dataclass(frozen=True, slots=True, kw_only=True)
class DiffRequest:
    """Everything one diff run needs.

    Attributes:
        old: Absolute path of the earlier snapshot.
        new: Absolute path of the later snapshot.
        output: Absolute path of the diff file to write.
        tool_version: The version recorded in the diff's metadata.
        force: Replace an existing output.
        batch_rows: The most rows written in one batch.
    """

    old: Path
    new: Path
    output: Path
    tool_version: str
    force: bool = False
    batch_rows: int = 1000


@dataclass(frozen=True, slots=True, kw_only=True)
class DiffRootSummary:
    """One root label of a finished diff.

    Attributes:
        label: The root's label.
        paired: Whether both snapshots hold the label.
        not_comparable: The capabilities present on exactly one side, sorted, then
            ``"content_hash"`` when the content hashes cannot be compared; empty when unpaired.
    """

    label: str
    paired: bool
    not_comparable: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class DiffResult:
    """What a finished diff run reports.

    Attributes:
        output: The diff file.
        changes: How many rows the file holds.
        tally: Row counts keyed by ``(category, noise, volatile)``.
        roots: One summary per root label, in ascending label order.
        notices: The warnings, in the order they were produced.
    """

    output: Path
    changes: int
    tally: Mapping[tuple[DiffCategory, bool, bool], int]
    roots: tuple[DiffRootSummary, ...]
    notices: tuple[Notice, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class RowQuery:
    """Which rows of a store ``show`` and ``export`` read.

    Attributes:
        categories: Keep only changes of these categories; empty keeps every category. A
            hidden row (self, noise, volatile) stays hidden unless its group is in ``include``.
        path_glob: Keep only rows whose ``path`` matches this ``fnmatch`` pattern; ``\\`` and
            ``/`` match each other, ``*`` crosses ``/``, and case is folded on a
            case-insensitive root. None keeps every path.
        include: The hidden groups of changes to show.
        all_rows: Every row, every other filter ignored.
        process: Keep only what a program of this name did, compared without case; result of ``procmon`` only.
        unexplained: Keep only changes whose ``explained`` is ``no``; result of ``procmon`` only.

    Example:
        >>> RowQuery().all_rows, RowQuery().path_glob
        (False, None)
    """

    categories: frozenset[DiffCategory] = frozenset()
    path_glob: str | None = None
    include: frozenset[IncludeGroup] = frozenset()
    all_rows: bool = False
    process: str | None = None
    unexplained: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class ExportResult:
    """What a finished export reports.

    Attributes:
        output: The file written.
        kind: What the exported store was.
        fmt: The format written.
        rows: How many rows the file holds (the CSV header not counted).
    """

    output: Path
    kind: StoreKind
    fmt: ExportFormat
    rows: int


@dataclass(frozen=True, slots=True, kw_only=True)
class TracedEvent:
    """One effect of an event of a Process Monitor log, as a :class:`~sysdelta.application.ports.Trace` takes it.

    Attributes:
        subject: The file, key or value the event names.
        shown_path: Its path as the log writes it.
        process_id: The number the log's events name the process by, not the process id of Windows.
        operation: The name of the operation.
        effect: What it did.
        time: When, as the reader of the log gives it.
        new_subject: The name a RENAME or a LINK gives; None for every other effect.
        new_shown_path: That name as the log writes it.
    """

    subject: Subject
    shown_path: str
    process_id: int
    operation: str
    effect: ChangeEffect
    time: str
    new_subject: Subject | None = None
    new_shown_path: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Act:
    r"""What one process did to a thing with one operation, all its events counted together.

    Attributes:
        process_id: The number the log's events name the process by.
        operation: The name of the operation.
        effect: What it did.
        events: How many events were counted.
        first_time: The time of the first of them in the order of the log.
        last_time: The time of the last of them.
        earlier: Whether it was done to something that had the name before: a file since deleted or replaced.
        via: The move or the key through which it reached the thing, written ``old -> new`` for a move and as
            the key's path (in the upper case keys are compared in) for a key; None when it was done to the
            thing itself.
        gave_name: Whether it is a LINK that gave the thing its name. A LINK without this mark only gave the
            file one more name.
    """

    process_id: int
    operation: str
    effect: ChangeEffect
    events: int
    first_time: str
    last_time: str
    earlier: bool = False
    via: str | None = None
    gave_name: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class DiffRootPaths:
    """Where one root of a diff lay on each side.

    Attributes:
        label: Its label.
        old_os_path: Its path in the old snapshot; None when only the new one has the root.
        new_os_path: Its path in the new snapshot; None when only the old one has the root.
        case_insensitive: Whether its names are compared without regard to case.
        is_registry: Whether it is a registry hive.
    """

    label: str
    old_os_path: str | None
    new_os_path: str | None
    case_insensitive: bool
    is_registry: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class ProcmonRequest:
    """What :class:`~sysdelta.application.ports.ExplainChanges` is asked for.

    Attributes:
        diff: Absolute path of the diff.
        logs: Absolute paths of the Process Monitor logs of one recording.
        output: Absolute path of the result file.
        tool_version: The version written into the result.
        user_sid: The SID of the user the logs call ``HKCU``; None to find it out.
        all_events: Whether reads and failed attempts are listed too.
        force: Whether an existing file at *output* may be replaced.
    """

    diff: Path
    logs: tuple[Path, ...]
    output: Path
    tool_version: str
    user_sid: str | None = None
    all_events: bool = False
    force: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class EventCounts:
    """How many events of the logs there were of each sort; one event can count in several.

    Attributes:
        read: All events the logs hold, whatever they are about.
        changing: Those between the two snapshots that changed something, or may have.
        outside_time: Those before the old snapshot or after the new one.
        outside_roots: Those that would have been listed, but for a place in no root of the diff.
        without_user: Those below ``HKCU`` that match nothing because the user is not known.
        write_back: Those with which System wrote for a program it does not name. Where that program is known
            they are listed with no change, and nor are those whose path is cut.
        damaged: Those that could not be read.
        unknown: Those between the two snapshots whose operation is not known.
    """

    read: int
    changing: int
    outside_time: int
    outside_roots: int
    without_user: int
    write_back: int
    damaged: int
    unknown: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ProcmonHead:
    """What a result file says about the whole run.

    Attributes:
        roots: The roots of the diff.
        user_sid: The SID of the user the logs call ``HKCU``; None when it is not known.
        events: How many events there were of each sort.
        notices: The warnings of the run.
    """

    roots: Sequence[DiffRootPaths]
    user_sid: str | None
    events: EventCounts
    notices: tuple[Notice, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class ProcmonResult:
    """What matching the logs with a diff gave.

    Attributes:
        output: The result file.
        changes: How many changes the diff holds.
        causes: How many causes were listed for them.
        user_sid: The SID of the user the logs call ``HKCU``; None when it is not known.
        events: How many events there were of each sort.
        tally: The number of changes per category, noise, volatile and how far they are explained.
        notices: The warnings of the run.
    """

    output: Path
    changes: int
    causes: int
    user_sid: str | None
    events: EventCounts
    tally: Mapping[tuple[DiffCategory, bool, bool, Explained], int]
    notices: tuple[Notice, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class CauseRow:
    """One row of a result of ``procmon`` with the numbers its change and its program go by.

    Two changes, or two programs, can read the same in every column; their numbers differ.

    Attributes:
        change_id: The number of the change; its rows follow each other.
        process_id: The number of the program; None when none is known.
        row: The row, keyed by ``PROCMON_COLUMNS``.
    """

    change_id: int
    process_id: int | None
    row: Mapping[str, object]


@dataclass(frozen=True, slots=True, kw_only=True)
class ResultFacts:
    """What a result of ``procmon`` keeps about the run that wrote it, and what limits its answers.

    Attributes:
        user_sid: The user taken for the log's ``HKCU``; None when it was not known.
        notices: The warnings about the logs and the diff.
    """

    user_sid: str | None
    notices: tuple[Notice, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class ProgramTotals:
    """What one program did to the visible changes that it explains, or possibly explains.

    Attributes:
        name: The name of the program.
        pid: Its process id; None when the log does not hold it.
        changes: How many of the changes it had a part in.
        events: How many of its events had a part in them. Reads and failed attempts have none.
    """

    name: str
    pid: int | None
    changes: int
    events: int


__all__ = [
    "DIFF_COLUMNS",
    "KEEP_REGISTRY_DATA_MAX_BYTES",
    "KEEP_TEXT_MAX_BYTES",
    "PROCMON_COLUMNS",
    "SNAPSHOT_COLUMNS",
    "Act",
    "CauseRow",
    "ContentPlan",
    "DiffRequest",
    "DiffResult",
    "DiffRootPaths",
    "DiffRootSummary",
    "EventCounts",
    "ExportResult",
    "HiveRequest",
    "Notice",
    "ProcmonHead",
    "ProcmonRequest",
    "ProcmonResult",
    "ProgramTotals",
    "RegistryRequest",
    "ResultFacts",
    "RootCounts",
    "RootRequest",
    "RootSummary",
    "RowQuery",
    "SnapshotRequest",
    "SnapshotResult",
    "StoredRoot",
    "TracedEvent",
    "WalkPlan",
    "WalkedEntry",
]
