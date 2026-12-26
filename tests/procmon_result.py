r"""Writes result files of ``procmon`` with exactly the rows a test names, through the store's own writer.

:data:`SAMPLE` holds a change of every sort: explained by two programs, not explained, hidden as noise, volatile
or self, deleted with only a read beside it, and a registry value without a name.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, TypedDict, Unpack

from pml_writer import APP

from sysdelta.adapters.store.procmon import write_procmon
from sysdelta.application.models import (
    Act,
    DiffRootPaths,
    EventCounts,
    Notice,
    ProcmonHead,
    ProcmonRequest,
    ProcmonResult,
)
from sysdelta.domain.enums import ChangeEffect, DiffCategory, Explained
from sysdelta.domain.procmon import LogProcess
from sysdelta.domain.procmon_paths import ChangeRow

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path

    from sysdelta.application.ports import ProcmonSink

HIVE: Final = "HKU\\.DEFAULT"
FIRST: Final = "2026-01-01T00:15:00.0000000Z"
LAST: Final = "2026-01-01T00:16:40.1234567Z"

INDEXER: Final = LogProcess(
    name="indexer.exe",
    pid=200,
    image_path="C:\\tools\\indexer.exe",
    user="NT AUTHORITY\\SYSTEM",
    command_line="indexer.exe --key hunter2",
)
#: The processes of a result, by their number in it.
PROCESSES: Final[Mapping[int, LogProcess]] = {1: APP, 2: INDEXER}
_ROOTS: Final = tuple(
    DiffRootPaths(label=label, old_os_path=path, new_os_path=path, case_insensitive=True, is_registry=label == HIVE)
    for label, path in (("work", "C:\\work"), (HIVE, HIVE))
)
_NO_EVENTS: Final = EventCounts(
    read=0, changing=0, outside_time=0, outside_roots=0, without_user=0, write_back=0, damaged=0, unknown=0
)


@dataclass(frozen=True, kw_only=True)
class Change:
    """One change of a result and what caused it."""

    number: int
    path: str
    category: DiffCategory = DiffCategory.MODIFIED
    explained: Explained = Explained.YES
    noise: bool = False
    volatile: bool = False
    value_name: str | None = None
    acts: Sequence[Act] = field(default=())

    @property
    def row(self) -> ChangeRow:
        in_registry = self.path.startswith("HKU")
        return ChangeRow(
            change_id=self.number,
            root=HIVE if in_registry else "work",
            path=self.path,
            value_name=self.value_name,
            category=self.category,
            noise=self.noise,
            volatile=self.volatile,
            changed=(),
            is_registry=in_registry,
            old_path=None,
        )


class Details(TypedDict, total=False):
    """What a test may set of an act beside who did what."""

    events: int
    first_time: str
    last_time: str
    earlier: bool
    via: str | None


def act(process: int, operation: str, effect: ChangeEffect, **details: Unpack[Details]) -> Act:
    """What the process with the number *process* did."""
    given: Details = {"events": 1, "first_time": FIRST, "last_time": LAST}
    given.update(details)
    return Act(process_id=process, operation=operation, effect=effect, **given)


def written_by(process: int, **details: Unpack[Details]) -> Act:
    return act(process, "WriteFile", ChangeEffect.WRITE, **details)


SAMPLE: Final = (
    Change(
        number=1,
        path="C:\\work\\a.txt",
        acts=(
            written_by(1, events=3),
            act(2, "SetBasicInformationFile", ChangeEffect.METADATA, earlier=True, via="C:\\old -> C:\\work"),
        ),
    ),
    Change(number=2, path="C:\\work\\b.txt", explained=Explained.NO),
    Change(number=3, path="C:\\work\\noisy.txt", category=DiffCategory.METADATA, noise=True, explained=Explained.NO),
    Change(
        number=4,
        path="C:\\work\\cache\\c.txt",
        category=DiffCategory.ADDED,
        volatile=True,
        acts=(act(1, "CreateFile", ChangeEffect.CREATE),),
    ),
    Change(
        number=5,
        path="C:\\work\\d.txt",
        category=DiffCategory.DELETED,
        explained=Explained.NO,
        acts=(act(2, "ReadFile", ChangeEffect.READ, events=2),),
    ),
    Change(
        number=6,
        path=f"{HIVE}\\App",
        value_name="",
        category=DiffCategory.SILENT,
        acts=(act(1, "RegSetValue", ChangeEffect.WRITE),),
    ),
    Change(number=7, path="C:\\work\\before.sdsnap", category=DiffCategory.SELF, explained=Explained.NO),
)


def write_result(
    output: Path,
    changes: Iterable[Change] = SAMPLE,
    processes: Mapping[int, LogProcess] = PROCESSES,
    *,
    user_sid: str | None = None,
    notices: tuple[Notice, ...] = (),
) -> Path:
    """Write *changes*, the *processes* their acts name and what the run said to the result file *output*."""
    inputs = [output.with_name("changes.sddiff"), output.with_name("log.pml")]
    for path in inputs:
        path.touch()
    request = ProcmonRequest(diff=inputs[0], logs=(inputs[1],), output=output, tool_version="0")

    def fill(sink: ProcmonSink) -> ProcmonResult:
        for number, process in processes.items():
            sink.add_process(number, process)
        for change in changes:
            sink.add_change(change.row, change.explained)
            for done in change.acts:
                sink.add_cause(change.number, done)
        sink.finish(ProcmonHead(roots=_ROOTS, user_sid=user_sid, events=_NO_EVENTS, notices=notices))
        return ProcmonResult(output=output, changes=0, causes=0, user_sid=None, events=_NO_EVENTS, tally={}, notices=())

    write_procmon(request, fill)
    return output


def damage(store: Path, statement: str) -> Path:
    """Run *statement* on the store, as another program could have."""
    with closing(sqlite3.connect(store)) as connection:
        connection.execute(statement)
        connection.commit()
    return store


__all__ = [
    "FIRST",
    "HIVE",
    "INDEXER",
    "LAST",
    "PROCESSES",
    "SAMPLE",
    "Change",
    "act",
    "damage",
    "write_result",
    "written_by",
]
