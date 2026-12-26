r"""Runs the whole match of made-up logs with a made-up diff, and reads the result file back in a few words per line.

Imported by bare name (``pythonpath`` in pyproject puts ``tests/`` on ``sys.path``). The files of a diff lie in
``C:\work``, its registry in the hives a test names. The old snapshot starts at :data:`pml_writer.NEW_YEAR` and
the new one ends an hour later.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final, NamedTuple

from pml_writer import APP, NEW_YEAR, SYSTEM, EventSpec, write_pml

from sysdelta.adapters.store.diff import diff_snapshots
from sysdelta.adapters.store.snapshot import create_snapshot
from sysdelta.application.models import DiffRequest, ProcmonRequest, ProcmonResult
from sysdelta.composition import build_testing
from sysdelta.domain.enums import Capability, EntryKind, HashAlgorithm, HashState, SourceKind
from sysdelta.domain.procmon import EventDetail, LogProcess
from sysdelta.domain.records import FileRecord, RootInfo, SnapshotMeta, SnapshotOptions

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path

    from sysdelta.domain.registry import RegistryItem

HOST: Final = "PC-ONE"
USER: Final = "S-1-5-21-1-2-3-1001"
OTHER_USER: Final = "S-1-5-21-1-2-3-1002"
STARTED: Final = "2026-01-01T00:00:00.000000Z"
FINISHED: Final = "2026-01-01T01:00:00.000000Z"
SECOND: Final = 10_000_000

INDEXER: Final = LogProcess(name="indexer.exe", pid=200, command_line="indexer.exe --key hunter2")
#: The processes of every log; an event names one by its position.
PROCESSES: Final = (APP, SYSTEM, INDEXER)
BY_APP, BY_SYSTEM, BY_INDEXER = range(3)


def entry(path: str, content: str = "a", *, changed_at: int = 1, **fields: Any) -> FileRecord:
    """A file of a snapshot, with ``/`` in its path."""
    digest = hashlib.sha256(content.encode()).hexdigest()
    return FileRecord(
        rel_path=path,
        kind=EntryKind.FILE,
        size=len(content),
        mtime_ns=changed_at,
        hash_state=HashState.HASHED,
        content_hash=digest,
        **fields,
    )


def folder(path: str, *, changed_at: int = 1) -> FileRecord:
    """A folder of a snapshot; ``.`` is the root itself."""
    return FileRecord(rel_path=path, kind=EntryKind.DIR, mtime_ns=changed_at)


@dataclass(frozen=True, kw_only=True)
class Side:
    """What one snapshot holds."""

    files: Sequence[FileRecord] = ()
    registry: Mapping[str, Sequence[RegistryItem]] = field(default_factory=dict[str, "Sequence[RegistryItem]"])


@dataclass(frozen=True, kw_only=True)
class DiffFacts:
    """What a diff says beside its changes."""

    os_path: str = "C:\\work"
    host: str = HOST
    started: str = STARTED
    finished: str = FINISHED


def _write_side(path: Path, side: Side, facts: DiffFacts) -> Path:
    writer = create_snapshot(path, force=False)
    try:
        if side.files:
            info = RootInfo(
                label="work",
                source_kind=SourceKind.PATH,
                os_path=facts.os_path,
                fs_type=None,
                case_insensitive=True,
                capabilities=frozenset({Capability.WIN_ATTRIBUTES, Capability.NLINK}),
            )
            writer.add_files(writer.add_root(info), side.files)
        for label, items in side.registry.items():
            info = RootInfo(
                label=label,
                source_kind=SourceKind.REGISTRY,
                os_path=label,
                fs_type=None,
                case_insensitive=True,
                capabilities=frozenset(),
            )
            writer.add_registry_items(writer.add_root(info), items)
        writer.finish(
            SnapshotMeta(
                tool_version="0.0.0",
                host=facts.host,
                os="Windows",
                os_release="11",
                started_utc=facts.started,
                finished_utc=facts.finished,
                hash_algorithm=HashAlgorithm.SHA256,
                options=SnapshotOptions(),
                self_paths=(),
                atime_policy="not_guaranteed",
            )
        )
    finally:
        writer.abort()
    return path


def write_diff(
    output: Path, old: Side, new: Side, facts: DiffFacts | None = None, *, old_facts: DiffFacts | None = None
) -> Path:
    """Write the diff of two made-up snapshots at *output* and leave nothing else there.

    *facts* hold for both snapshots unless *old_facts* say something else of the old one.
    """
    facts = facts or DiffFacts()
    snapshots = [
        _write_side(output.with_name("old.sdsnap"), old, old_facts or facts),
        _write_side(output.with_name("new.sdsnap"), new, facts),
    ]
    diff_snapshots(DiffRequest(old=snapshots[0], new=snapshots[1], output=output, tool_version="0"))
    for snapshot in snapshots:
        snapshot.unlink()
    return output


# --- events ---


def event(operation: str, path: str, *, by: int = BY_APP, result: str = "SUCCESS", **detail: Any) -> EventSpec:
    """An event a quarter of an hour after the old snapshot began."""
    return EventSpec(
        operation=operation,
        path=path,
        result=result,
        detail=EventDetail(**detail),
        process=by,
        filetime=NEW_YEAR + 900 * SECOND,
    )


def write(path: str, *, by: int = BY_APP, paging: bool = False) -> EventSpec:
    return event("WriteFile", path, by=by, paging=paging)


def write_back(path: str) -> EventSpec:
    """A paging write by System."""
    return write(path, by=BY_SYSTEM, paging=True)


def create(path: str, *, by: int = BY_APP) -> EventSpec:
    return event("CreateFile", path, by=by, open_result="Created")


def delete(path: str) -> EventSpec:
    return event("SetDispositionInformationFile", path, delete=True)


def open_to_delete(path: str) -> EventSpec:
    """Open the file so that it goes when it is closed."""
    return event("CreateFile", path, open_result="Opened", delete_on_close=True)


def take_back(path: str, *, by: int = BY_APP) -> EventSpec:
    """Say that the file, marked for deletion before, stays."""
    return event("SetDispositionInformationFile", path, by=by, delete=False)


def rename(old: str, new: str) -> EventSpec:
    return event("SetRenameInformationFile", old, new_path=new)


def map_for_writing(path: str, *, result: str = "FILE LOCKED WITH WRITERS") -> EventSpec:
    return event("CreateFileMapping", path, result=result, page_protection="PAGE_READWRITE")


def set_times(path: str, *, by: int = BY_APP) -> EventSpec:
    return event("SetBasicInformationFile", path, by=by)


# --- the run and its result ---


class Row(NamedTuple):
    """One change of the result and what caused it, each cause in one line."""

    explained: str
    causes: list[str]


@dataclass(frozen=True, kw_only=True)
class Outcome:
    """The result of a run and what its file says."""

    result: ProcmonResult
    rows: Mapping[str, Row]
    meta: Mapping[str, str]
    processes: list[str]

    def notice(self, code: str) -> str:
        """The message of the one notice *code*."""
        (message,) = [one.message for one in self.result.notices if one.code == code]
        return message

    @property
    def codes(self) -> list[str]:
        return [one.code.value for one in self.result.notices]


_CAUSES: Final = (
    "SELECT causes.change_id, name, operation, effect, events, earlier, via "
    "FROM causes JOIN processes USING (process_id) ORDER BY cause_id"
)


def _in_words(cause: Sequence[Any]) -> str:
    _, name, operation, effect, events, earlier, via = cause
    count = f" x{events}" if events != 1 else ""
    return f"{name} {operation} {effect}{count}{' earlier' if earlier else ''}{f' via {via}' if via else ''}"


def read_result(result: ProcmonResult) -> Outcome:
    r"""Read the result file; a row goes by its category and path, a value by ``path = name``."""
    with closing(sqlite3.connect(result.output)) as connection:
        causes: dict[int, list[str]] = {}
        for cause in connection.execute(_CAUSES):
            causes.setdefault(cause[0], []).append(_in_words(cause))
        rows = {
            f"{category} {path}" + ("" if name is None else f" = {name}"): Row(explained, causes.get(number, []))
            for number, category, path, name, explained in connection.execute(
                "SELECT change_id, category, path, value_name, explained FROM changes ORDER BY change_id"
            )
        }
        meta = dict(connection.execute("SELECT key, value FROM meta"))
        processes = [name for (name,) in connection.execute("SELECT name FROM processes ORDER BY process_id")]
    assert json.loads(meta["events"])["read"] == result.events.read
    return Outcome(result=result, rows=rows, meta=meta, processes=processes)


@dataclass(frozen=True)
class Bench:
    """One folder with a diff, logs and a result."""

    folder: Path

    @property
    def output(self) -> Path:
        return self.folder / "result.sdproc"

    def diff(self, old: Side, new: Side, facts: DiffFacts | None = None, *, old_facts: DiffFacts | None = None) -> Path:
        return write_diff(self.folder / "changes.sddiff", old, new, facts, old_facts=old_facts)

    def log(self, events: Iterable[EventSpec], *, name: str = "log.pml", host: str = HOST) -> Path:
        return write_pml(self.folder / name, processes=PROCESSES, events=events, host=host)

    def request(self, diff: Path, *logs: Path, **options: Any) -> ProcmonRequest:
        return ProcmonRequest(diff=diff, logs=logs, output=self.output, tool_version="1.2.3", **options)

    def explain(self, diff: Path, *logs: Path, **options: Any) -> Outcome:
        """Match *logs* with *diff* the way the program does."""
        return read_result(build_testing().explain_changes(self.request(diff, *logs, **options)))

    def one_file(self, *events: EventSpec, old: str = "a", new: str = "b", **options: Any) -> Row:
        r"""What *events* say about a change of ``C:\work\a.txt``."""
        diff = self.diff(Side(files=[entry("a.txt", old)]), Side(files=[entry("a.txt", new, changed_at=2)]))
        (row,) = self.explain(diff, self.log(events), **options).rows.values()
        return row


__all__ = [
    "APP",
    "BY_APP",
    "BY_INDEXER",
    "BY_SYSTEM",
    "FINISHED",
    "HOST",
    "INDEXER",
    "OTHER_USER",
    "PROCESSES",
    "SECOND",
    "STARTED",
    "USER",
    "Bench",
    "DiffFacts",
    "Outcome",
    "Row",
    "Side",
    "create",
    "delete",
    "entry",
    "event",
    "folder",
    "map_for_writing",
    "open_to_delete",
    "read_result",
    "rename",
    "set_times",
    "take_back",
    "write",
    "write_back",
    "write_diff",
]
