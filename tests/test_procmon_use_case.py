r"""Naming the programs behind the changes of a diff, from the snapshots to the result file.

Every expected cause was written down from the rules, not from a run.
"""

from __future__ import annotations

import functools
import json
import os
import sqlite3
import sys
import time
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from pml_writer import NEW_YEAR, write_csv_log, write_pml
from procmon_bench import (
    APP,
    BY_INDEXER,
    BY_SYSTEM,
    OTHER_USER,
    PROCESSES,
    SECOND,
    USER,
    Bench,
    DiffFacts,
    Row,
    Side,
    create,
    delete,
    entry,
    event,
    folder,
    map_for_writing,
    open_to_delete,
    rename,
    set_times,
    take_back,
    write,
    write_back,
)
from registry_factory import key, value

from sysdelta.adapters.procmon.logs import open_logs
from sysdelta.adapters.store.changes import open_changes
from sysdelta.adapters.store.procmon import open_trace, write_procmon
from sysdelta.application.procmon import ProcmonPorts, explain_changes
from sysdelta.domain.enums import DiffCategory, EntryKind, Explained
from sysdelta.domain.errors import LogFormatError, LogSelectionError, OutputExistsError, StoreAccessError
from sysdelta.domain.records import FileRecord

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator, Sequence

    from pml_writer import EventSpec

    from sysdelta.application.ports import ExplainChanges, LogSource
    from sysdelta.domain.procmon import LogEvent, ProcessSeen
    from sysdelta.domain.registry import RegistryItem

pytestmark = pytest.mark.os_agnostic

A = "C:\\work\\a.txt"
MAP = "app.exe CreateFileMapping possible"
WRITE = "app.exe WriteFile write"
BACK = "System WriteFile write_back"
RENAME = "app.exe SetRenameInformationFile rename"


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    return Bench(tmp_path)


# --- judging one file ---


@pytest.mark.parametrize(
    ("events", "expected"),
    [
        pytest.param([], Row("no", []), id="nothing"),
        pytest.param([write(A)] * 3, Row("yes", [f"{WRITE} x3"]), id="written three times"),
        pytest.param([write_back(A)], Row("possible", [BACK]), id="write-back alone"),
        pytest.param([write(A), write_back(A)], Row("yes", [WRITE]), id="write-back beside a writer"),
        pytest.param([map_for_writing(A), write_back(A)], Row("possible", [MAP, BACK]), id="write-back and mapping"),
        pytest.param([map_for_writing(A), write(A)], Row("yes", [WRITE]), id="mapping beside a writer"),
        pytest.param([write(A, by=BY_SYSTEM)], Row("yes", ["System WriteFile write"]), id="System without paging"),
        pytest.param([write_back("C:\\work\\a.t")], Row("no", []), id="cut System path"),
        pytest.param(
            [map_for_writing(A), set_times(A, by=BY_INDEXER)],
            Row("possible", [MAP, "indexer.exe SetBasicInformationFile metadata"]),
            id="mapped, times set by an indexer",
        ),
        pytest.param([event("ReadFile", A), event("WriteFile", A, result="ACCESS DENIED")], Row("no", []), id="read"),
    ],
)
def test_a_changed_file(bench: Bench, events: list[EventSpec], expected: Row) -> None:
    assert bench.one_file(*events) == expected


def test_reads_and_failures_are_listed_when_asked_for_and_explain_nothing(bench: Bench) -> None:
    events = [event("ReadFile", A), event("WriteFile", A, result="ACCESS DENIED")]

    assert bench.one_file(*events, all_events=True) == Row("no", ["app.exe ReadFile read", "app.exe WriteFile failed"])


def test_a_mapping_stays_listed_when_the_folder_above_moves_away_and_back(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("sub/a.txt")]), Side(files=[entry("sub/a.txt", "b", changed_at=2)]))
    away, back = ("C:\\work\\sub", "C:\\work\\tmp"), ("C:\\work\\tmp", "C:\\work\\sub")
    events = [map_for_writing("C:\\work\\sub\\a.txt"), rename(*away), rename(*back)]

    row = bench.explain(diff, bench.log(events)).rows["modified C:\\work\\sub\\a.txt"]

    # The renames explain a file that another one replaced, and leave the program that mapped it to be seen.
    assert row.explained == "yes"
    assert MAP in [cause.partition(" via ")[0] for cause in row.causes]


def test_a_mapping_stays_listed_when_only_the_case_of_the_folder_changes(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("sub/a.txt")]), Side(files=[entry("SUB/a.txt", "b", changed_at=2)]))
    events = [map_for_writing("C:\\work\\sub\\a.txt"), rename("C:\\work\\sub", "C:\\work\\SUB")]

    row = bench.explain(diff, bench.log(events)).rows["modified C:\\work\\SUB\\a.txt"]

    assert MAP in [cause.partition(" via ")[0] for cause in row.causes]


# --- a hard link ---

BAK = "C:\\work\\bak.txt"
LINK = "indexer.exe SetLinkInformationFile link"


def link(existing: str, new: str) -> EventSpec:
    return event("SetLinkInformationFile", existing, by=BY_INDEXER, new_path=f"\\??\\{new}")


def test_a_link_does_not_hide_the_program_that_may_have_written_the_file(bench: Bench) -> None:
    diff = bench.diff(
        Side(files=[entry("a.txt")]),
        Side(files=[entry("a.txt", "b", changed_at=2), entry("bak.txt", "b", changed_at=2)]),
    )

    assert bench.explain(diff, bench.log([map_for_writing(A), link(A, BAK)])).rows == {
        f"modified {A}": Row("possible", [MAP, LINK]),
        f"added {BAK}": Row("yes", [LINK]),
    }


@pytest.mark.parametrize(
    ("category", "changed", "explained"),
    [
        pytest.param("modified", entry("a.txt", "b", nlink=2, changed_at=2), "no", id="modified"),
        pytest.param("silent", entry("a.txt", "b", nlink=2), "no", id="silent"),
        pytest.param("metadata", entry("a.txt", nlink=2), "yes", id="metadata"),
        pytest.param(
            "type_changed", FileRecord(rel_path="a.txt", kind=EntryKind.SYMLINK, link_target="b"), "no", id="type"
        ),
    ],
)
def test_a_link_alone_explains_only_the_metadata_of_the_linked_file(
    bench: Bench, category: str, changed: FileRecord, explained: str
) -> None:
    diff = bench.diff(Side(files=[entry("a.txt", nlink=1)]), Side(files=[changed]))

    assert bench.explain(diff, bench.log([link(A, BAK)])).rows == {f"{category} {A}": Row(explained, [LINK])}


@pytest.mark.parametrize(
    ("events", "causes"),
    [
        pytest.param([write(A), link(A, BAK)], [WRITE, LINK], id="before the link"),
        pytest.param([link(A, BAK), write(A)], [LINK, WRITE], id="through the existing name"),
        pytest.param([link(A, BAK), write(BAK)], [LINK, WRITE], id="through the new name"),
    ],
)
def test_a_write_through_either_name_of_a_linked_file_explains_both(
    bench: Bench, events: list[EventSpec], causes: list[str]
) -> None:
    old = [entry("a.txt"), entry("bak.txt")]
    new = [entry("a.txt", "b", changed_at=2), entry("bak.txt", "b", changed_at=2)]

    rows = bench.explain(bench.diff(Side(files=old), Side(files=new)), bench.log(events)).rows

    assert rows == {f"modified {A}": Row("yes", causes), f"modified {BAK}": Row("yes", causes)}


def test_a_link_over_a_file_explains_the_new_content_of_its_name(bench: Bench) -> None:
    diff = bench.diff(
        Side(files=[entry("a.txt", "b", changed_at=2), entry("bak.txt")]),
        Side(files=[entry("a.txt", "b", changed_at=2), entry("bak.txt", "b", changed_at=2)]),
    )

    rows = bench.explain(diff, bench.log([map_for_writing(BAK), link(A, BAK)])).rows

    assert rows == {f"modified {BAK}": Row("yes", [LINK])}


# --- a deletion that is taken back ---

WORK = "C:\\work"
FILE = "C:\\work\\a.txt"
DELETE = "app.exe SetDispositionInformationFile delete"
CREATE = "app.exe CreateFile create"


@pytest.mark.parametrize(
    ("made", "stays"),
    [
        ([create(f"{WORK}\\t.tmp"), delete(f"{WORK}\\t.tmp")], take_back(f"{WORK}\\t.tmp")),
        ([create(f"{WORK}\\t.tmp"), delete(f"{WORK}\\t.tmp")], take_back(f"{WORK}\\t.tmp", by=BY_INDEXER)),
        (
            [create(f"{WORK}\\t.tmp"), event("SetDispositionInformationEx", f"{WORK}\\t.tmp", delete=True)],
            event("SetDispositionInformationEx", f"{WORK}\\t.tmp", delete=False),
        ),
    ],
    ids=["by the same program", "by another program", "the newer call"],
)
@pytest.mark.parametrize("name", ["log.pml", "log.csv"])
def test_a_file_whose_deletion_was_taken_back_keeps_its_writer(
    bench: Bench, made: list[EventSpec], stays: EventSpec, name: str
) -> None:
    diff = bench.diff(Side(files=[entry("b.txt")]), Side(files=[entry("b.txt"), entry("a.txt")]))
    moved = replace(rename(f"{WORK}\\t.tmp", f"{WORK}\\a.txt"), process=BY_INDEXER)
    events = [*made, write(f"{WORK}\\t.tmp"), stays, moved]
    log = bench.log(events) if name == "log.pml" else _csv(bench, events, name)

    assert bench.explain(diff, log).rows == {
        f"added {WORK}\\a.txt": Row("yes", [CREATE, WRITE, "indexer.exe SetRenameInformationFile rename"])
    }


def test_a_mapped_file_whose_deletion_was_taken_back_is_possibly_changed(bench: Bench) -> None:
    row = bench.one_file(map_for_writing(FILE), delete(FILE), take_back(FILE))

    assert row == Row("possible", ["app.exe CreateFileMapping possible"])


def test_a_deletion_marked_again_after_it_was_taken_back_is_one(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt"), entry("b.txt")]), Side(files=[entry("b.txt")]))
    log = bench.log([delete(FILE), take_back(FILE), delete(FILE)])

    assert bench.explain(diff, log).rows == {f"deleted {FILE}": Row("yes", [DELETE])}


def test_a_deletion_is_not_taken_back_by_a_failed_attempt_or_for_a_stream(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt"), entry("b.txt")]), Side(files=[entry("b.txt")]))
    log = bench.log([delete(FILE), replace(take_back(FILE), result="ACCESS DENIED"), take_back(f"{FILE}:note")])

    assert bench.explain(diff, log).rows == {f"deleted {FILE}": Row("yes", [DELETE])}


def test_taking_back_for_a_file_made_anew_leaves_the_deletion_before_it(bench: Bench) -> None:
    row = bench.one_file(write(FILE), delete(FILE), create(FILE), take_back(FILE), write(FILE, by=BY_INDEXER))

    assert row == Row("yes", [f"{WRITE} earlier", f"{DELETE} earlier", CREATE, "indexer.exe WriteFile write"])


def test_a_taken_back_deletion_does_not_explain_the_folder(bench: Bench) -> None:
    diff = bench.diff(
        Side(files=[folder("."), entry("a.txt"), entry("b.txt")]),
        Side(files=[folder(".", changed_at=2), entry("a.txt")]),
    )
    log = bench.log([delete(f"{WORK}\\b.txt"), delete(FILE), take_back(FILE)])

    assert bench.explain(diff, log).rows == {
        f"metadata {WORK}": Row("yes", ["app.exe SetDispositionInformationFile child"]),
        f"deleted {WORK}\\b.txt": Row("yes", [DELETE]),
    }


@pytest.mark.parametrize(
    "events",
    [
        [open_to_delete(FILE), take_back(FILE)],
        [open_to_delete(FILE), take_back(FILE, by=BY_INDEXER)],
        [open_to_delete(FILE), event("SetDispositionInformationEx", FILE, delete=False)],
        [open_to_delete(FILE), delete(FILE), take_back(FILE)],
        [delete(FILE), open_to_delete(FILE), take_back(FILE)],
    ],
    ids=["by the same program", "by another program", "the newer call", "a mark after it", "a mark before it"],
)
@pytest.mark.parametrize("name", ["log.pml", "log.csv"])
def test_a_file_opened_to_be_deleted_on_close_is_deleted_whatever_takes_a_mark_back(
    bench: Bench, events: list[EventSpec], name: str
) -> None:
    diff = bench.diff(
        Side(files=[folder("."), entry("a.txt"), entry("b.txt")]),
        Side(files=[folder(".", changed_at=2), entry("b.txt")]),
    )
    log = bench.log(events) if name == "log.pml" else _csv(bench, events, name)

    assert bench.explain(diff, log).rows == {
        f"metadata {WORK}": Row("yes", ["app.exe CreateFile child"]),
        f"deleted {FILE}": Row("yes", ["app.exe CreateFile delete"]),
    }


def test_a_file_made_anew_after_it_was_deleted_on_close_is_another_one(bench: Bench) -> None:
    row = bench.one_file(open_to_delete(FILE), take_back(FILE), create(FILE), write(FILE, by=BY_INDEXER))

    assert row == Row("yes", ["app.exe CreateFile delete earlier", CREATE, "indexer.exe WriteFile write"])


# --- a network share ---

SHARE = "\\\\srv\\share"
#: How Windows words the new name of a file on a share.
SHARE_IN_NEW_NAMES = "\\??\\UNC\\srv\\share"


def _on_the_share(bench: Bench, old: list[FileRecord], new: list[FileRecord], root: str = SHARE) -> Path:
    return bench.diff(Side(files=old), Side(files=new), DiffFacts(os_path=root))


def test_a_file_renamed_on_a_share_is_found_under_both_names(bench: Bench) -> None:
    diff = _on_the_share(bench, [entry("z.txt")], [entry("a.txt", "b")])
    log = bench.log([write(f"{SHARE}\\z.txt"), rename(f"{SHARE}\\z.txt", f"{SHARE_IN_NEW_NAMES}\\a.txt")])

    assert bench.explain(diff, log).rows == {
        f"added {SHARE}\\a.txt": Row("yes", [WRITE, RENAME]),
        f"deleted {SHARE}\\z.txt": Row("yes", [WRITE, RENAME]),
    }


def test_a_link_made_on_a_share_explains_both_names(bench: Bench) -> None:
    diff = _on_the_share(bench, [entry("z.txt", nlink=1)], [entry("z.txt", nlink=2), entry("a.txt", nlink=2)])
    log = bench.log([link(f"{SHARE}\\z.txt", "UNC\\srv\\share\\a.txt")])

    assert bench.explain(diff, log).rows == {
        f"added {SHARE}\\a.txt": Row("yes", [LINK]),
        f"metadata {SHARE}\\z.txt": Row("yes", [LINK]),
    }


def test_a_long_path_root_on_a_share_meets_the_log(bench: Bench) -> None:
    root = "\\\\?\\UNC\\srv\\share"
    diff = _on_the_share(bench, [entry("a.txt")], [entry("a.txt", "b", changed_at=2)], root)

    result = bench.explain(diff, bench.log([write(f"{SHARE}\\a.txt")]))

    assert result.rows == {f"modified {root}\\a.txt": Row("yes", [WRITE])}
    assert (result.result.events.outside_roots, result.codes) == (0, [])


def test_a_local_folder_called_unc_keeps_its_name(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("UNC/z.txt")]), Side(files=[entry("UNC/a.txt", "b")]))
    log = bench.log([rename("C:\\work\\UNC\\z.txt", "\\??\\C:\\work\\UNC\\a.txt")])

    assert bench.explain(diff, log).rows == {
        "added C:\\work\\UNC\\a.txt": Row("yes", [RENAME]),
        "deleted C:\\work\\UNC\\z.txt": Row("yes", [RENAME]),
    }


# --- a new name that is a stream ---

#: The trick by which a running program deletes itself: its content moves into a stream, then its file goes.
TOOL = "C:\\work\\tool.exe"
INTO_STREAM = "indexer.exe SetRenameInformationFile write"


@pytest.mark.parametrize("stream", [":x", ":x:$DATA", f"{TOOL}:x", f"\\??\\{TOOL}:x", "tool.exe:x"])
def test_a_program_that_deletes_itself_through_a_stream_changed_only_its_own_file(bench: Bench, stream: str) -> None:
    old = [entry("tool.exe"), entry("b.txt"), entry("sub/c.txt")]
    new = [entry("b.txt", "b", changed_at=2), entry("sub/c.txt", "b", changed_at=2)]
    itself = [replace(one, process=BY_INDEXER) for one in (rename(TOOL, stream), delete(TOOL))]

    result = bench.explain(bench.diff(Side(files=old), Side(files=new)), bench.log([write("C:\\work\\b.txt"), *itself]))

    assert result.rows == {
        "modified C:\\work\\b.txt": Row("yes", [WRITE]),
        "modified C:\\work\\sub\\c.txt": Row("no", []),
        f"deleted {TOOL}": Row("yes", [INTO_STREAM, "indexer.exe SetDispositionInformationFile delete"]),
    }


def test_a_file_whose_content_moved_into_a_stream_was_changed_by_it(bench: Bench) -> None:
    assert bench.one_file(map_for_writing(A), rename(A, ":x"), new="") == Row(
        "yes", ["app.exe SetRenameInformationFile write"]
    )


@pytest.mark.parametrize("old", [f"{A}:x", f"{A}:x:$DATA"])
@pytest.mark.parametrize("new", [":y", f"{A}:y", "::$DATA"])
def test_a_stream_that_gets_another_name_is_metadata_of_its_file(bench: Bench, old: str, new: str) -> None:
    assert bench.one_file(rename(old, new)) == Row("no", ["app.exe SetRenameInformationFile metadata"])


@pytest.mark.parametrize("same", ["::$DATA", f"{A}::$DATA", f"\\??\\{A}::$DATA"])
def test_the_unnamed_stream_as_the_new_name_is_the_file_itself(bench: Bench, same: str) -> None:
    diff = bench.diff(
        Side(files=[entry("a.txt"), entry("b.txt")]),
        Side(files=[entry("a.txt", "b", changed_at=2), entry("b.txt", "b", changed_at=2)]),
    )

    result = bench.explain(diff, bench.log([rename(A, same), write("C:\\work\\b.txt")]))

    assert result.rows == {
        f"modified {A}": Row("no", ["app.exe SetRenameInformationFile metadata"]),
        "modified C:\\work\\b.txt": Row("yes", [WRITE]),
    }


def test_the_unnamed_stream_of_another_file_is_a_new_name(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("b.txt")]))

    rows = bench.explain(diff, bench.log([rename(A, "C:\\work\\b.txt::$DATA")])).rows

    assert rows == {f"deleted {A}": Row("yes", [RENAME]), "added C:\\work\\b.txt": Row("yes", [RENAME])}


def test_a_link_to_a_stream_gives_nothing_a_new_name(bench: Bench) -> None:
    diff = bench.diff(
        Side(files=[entry("a.txt", nlink=1), entry("sub/c.txt")]),
        Side(files=[entry("a.txt", nlink=2), entry("sub/c.txt", "b", changed_at=2)]),
    )
    link = event("SetLinkInformationFile", A, new_path=":x")

    assert bench.explain(diff, bench.log([link])).rows == {
        f"metadata {A}": Row("yes", ["app.exe SetLinkInformationFile metadata"]),
        "modified C:\\work\\sub\\c.txt": Row("no", []),
    }


def test_a_registry_key_may_be_called_like_a_stream(bench: Bench) -> None:
    old, new = (Side(registry=_hive(key(1, ""), key(2, name))) for name in ("Old", ":x"))
    log = bench.log([event("RegRenameKey", "HKCU\\Old", new_path=":x")])

    assert bench.explain(bench.diff(old, new), log).rows == {
        f"added HKU\\{USER}\\:x": Row("yes", ["app.exe RegRenameKey rename"]),
        f"deleted HKU\\{USER}\\Old": Row("yes", ["app.exe RegRenameKey rename"]),
    }


# --- a whole recording ---


def test_the_files_of_a_recording(bench: Bench) -> None:
    old = [
        entry("attributes.txt", win_attributes=0),
        entry("before.txt"),
        entry("edited.txt"),
        entry("existing.txt", nlink=1),
        entry("gone.txt"),
        entry("mapped.txt"),
        entry("stream.txt"),
        folder("sub"),
        entry("sub/x.txt"),
        entry("target.txt"),
        entry("times.txt"),
    ]
    new = [
        entry("after.txt"),
        entry("attributes.txt", win_attributes=1),
        entry("edited.txt", "b", changed_at=2),
        entry("existing.txt", nlink=2),
        entry("in.txt"),
        entry("linked.txt", nlink=2),
        entry("mapped.txt", "b", changed_at=2),
        folder("moved"),
        entry("moved/x.txt"),
        entry("new.txt"),
        entry("stream.txt", changed_at=2),
        entry("target.txt", "b", changed_at=2),
        entry("times.txt", changed_at=2),
    ]
    diff = bench.diff(Side(files=old), Side(files=new))
    work = "C:\\work\\"
    link = event("SetLinkInformationFile", f"{work}existing.txt", new_path=f"\\??\\{work}linked.txt")
    log = bench.log(
        [
            create(f"{work}new.txt"),
            write(f"{work}new.txt"),
            write(f"{work}edited.txt"),
            delete(f"{work}gone.txt"),
            rename(f"{work}before.txt", f"{work}after.txt"),
            create(f"{work}target.tmp"),
            write(f"{work}target.tmp"),
            rename(f"{work}target.tmp", f"{work}target.txt"),
            link,
            write("C:\\other\\in.txt", by=BY_INDEXER),
            rename("C:\\other\\in.txt", f"{work}in.txt"),
            rename(f"{work}sub", f"{work}moved"),
            map_for_writing(f"{work}mapped.txt"),
            set_times(f"{work}times.txt"),
            set_times(f"{work}attributes.txt"),
            write(f"{work}stream.txt:extra"),
        ]
    )

    result = bench.explain(diff, log)

    moved = f"via {work}sub -> {work}moved"
    linked = "app.exe SetLinkInformationFile link"
    set_info = "app.exe SetBasicInformationFile metadata"
    assert result.rows == {
        f"added {work}after.txt": Row("yes", [RENAME]),
        f"metadata {work}attributes.txt": Row("yes", [set_info]),
        f"deleted {work}before.txt": Row("yes", [RENAME]),
        f"modified {work}edited.txt": Row("yes", [WRITE]),
        f"metadata {work}existing.txt": Row("yes", [linked]),
        f"deleted {work}gone.txt": Row("yes", ["app.exe SetDispositionInformationFile delete"]),
        f"added {work}in.txt": Row("yes", ["indexer.exe WriteFile write", RENAME]),
        f"added {work}linked.txt": Row("yes", [linked]),
        f"modified {work}mapped.txt": Row("possible", [MAP]),
        f"added {work}moved": Row("yes", [RENAME]),
        f"added {work}moved\\x.txt": Row("yes", [f"{RENAME} {moved}"]),
        f"added {work}new.txt": Row("yes", ["app.exe CreateFile create", WRITE]),
        f"metadata {work}stream.txt": Row("yes", ["app.exe WriteFile metadata"]),
        f"deleted {work}sub": Row("yes", [RENAME]),
        f"deleted {work}sub\\x.txt": Row("yes", [f"{RENAME} {moved}"]),
        f"modified {work}target.txt": Row("yes", ["app.exe CreateFile create", WRITE, RENAME]),
        f"metadata {work}times.txt": Row("yes", [set_info]),
    }
    assert (result.result.changes, result.result.events.outside_roots) == (17, 1)
    assert result.result.causes == sum(len(row.causes) for row in result.rows.values())


def _hive(*items: RegistryItem) -> dict[str, Sequence[RegistryItem]]:
    return {f"HKU\\{USER}": items}


def test_the_registry_of_a_recording(bench: Bench) -> None:
    old = Side(
        registry=_hive(
            key(1, ""),
            key(2, "App"),
            value(2, "changed"),
            value(2, "gone"),
            key(3, "App\\Dead"),
            key(4, "App\\Old"),
            value(4, "v"),
        )
    )
    new = Side(
        registry=_hive(
            key(1, ""),
            key(2, "App"),
            value(2, "", b"2"),
            value(2, "changed", b"2"),
            key(3, "App\\Fresh"),
            key(4, "App\\New"),
            value(4, "v"),
        )
    )
    app = "HKCU\\App"
    log = bench.log(
        [
            event("RegSetValue", f"{app}\\changed"),
            event("RegSetValue", f"{app}\\(Default)"),
            event("RegDeleteValue", f"{app}\\gone"),
            event("RegDeleteKey", f"{app}\\Dead"),
            event("RegCreateKey", f"{app}\\Fresh", key_created=True),
            event("RegRenameKey", f"{app}\\Old", new_path="New"),
        ]
    )

    result = bench.explain(bench.diff(old, new), log)

    hive, renamed, moved = f"HKU\\{USER}\\App", "app.exe RegRenameKey rename", f"via {app}\\Old -> {app}\\New"
    assert result.rows == {
        f"added {hive} = ": Row("yes", ["app.exe RegSetValue write"]),
        f"silent {hive} = changed": Row("yes", ["app.exe RegSetValue write"]),
        f"deleted {hive} = gone": Row("yes", ["app.exe RegDeleteValue delete"]),
        f"deleted {hive}\\Dead": Row("yes", ["app.exe RegDeleteKey delete"]),
        f"added {hive}\\Fresh": Row("yes", ["app.exe RegCreateKey create"]),
        f"added {hive}\\New": Row("yes", [renamed]),
        f"added {hive}\\New = v": Row("yes", [f"{renamed} {moved}"]),
        f"deleted {hive}\\Old": Row("yes", [renamed]),
        f"deleted {hive}\\Old = v": Row("yes", [f"{renamed} {moved}"]),
    }
    assert result.result.user_sid == result.meta["user_sid"] == USER


def test_a_changed_folder_names_the_program_that_made_a_file_in_it(bench: Bench) -> None:
    old = [folder("sub")]
    new = [folder("sub", changed_at=2), entry("sub/a.txt")]
    events = [create("C:\\work\\sub\\a.txt"), write_back("C:\\work\\sub\\a.txt"), write_back("C:\\work\\sub")]

    result = bench.explain(bench.diff(Side(files=old), Side(files=new)), bench.log(events))

    assert result.rows["metadata C:\\work\\sub"] == Row("yes", ["app.exe CreateFile child"])


def test_a_set_value_explains_the_time_of_its_key(bench: Bench) -> None:
    old = Side(registry=_hive(key(1, "App"), value(1, "v")))
    new = Side(registry=_hive(key(1, "App", last_write=2), value(1, "v", b"2")))

    result = bench.explain(bench.diff(old, new), bench.log([event("RegSetValue", "HKCU\\App\\v")]))

    assert result.rows[f"metadata HKU\\{USER}\\App"] == Row("yes", ["app.exe RegSetValue child"])


def test_a_folder_that_became_a_link_is_explained_by_its_reparse_point(bench: Bench) -> None:
    link = FileRecord(rel_path="sub", kind=EntryKind.SYMLINK, link_target="C:\\other")
    diff = bench.diff(Side(files=[folder("sub")]), Side(files=[link]))
    log = bench.log([event("FileSystemControl", "C:\\work\\sub", control="FSCTL_SET_REPARSE_POINT")])

    assert bench.explain(diff, log).rows == {
        "type_changed C:\\work\\sub": Row("yes", ["app.exe FileSystemControl metadata"])
    }


def test_the_tally_counts_every_change_once(bench: Bench) -> None:
    old = [entry("a.txt"), entry("b.txt"), entry("c.txt"), entry("t.txt", atime_ns=1)]
    new = [entry("a.txt", "b"), entry("b.txt", "b"), entry("c.txt", "b"), entry("t.txt", atime_ns=2)]
    log = bench.log([write(A), map_for_writing("C:\\work\\b.txt")])

    result = bench.explain(bench.diff(Side(files=old), Side(files=new)), log).result

    # The files kept their times, so their new content is a silent change.
    silent = DiffCategory.SILENT
    assert result.tally == {
        (silent, False, False, Explained.YES): 1,
        (silent, False, False, Explained.POSSIBLE): 1,
        (silent, False, False, Explained.NO): 1,
        (DiffCategory.METADATA, True, False, Explained.NO): 1,
    }
    assert result.changes == 4


# --- who HKCU is ---


def _two_users(bench: Bench) -> Path:
    def side(data: bytes) -> Side:
        return Side(registry={f"HKU\\{sid}": [key(1, "App"), value(1, "v", data)] for sid in (USER, OTHER_USER)})

    return bench.diff(side(b"1"), side(b"2"))


HKCU_WRITE = event("RegSetValue", "HKCU\\App\\v")
# The keys keep their times, so a new value is a silent change.
MINE, THEIRS = (f"silent HKU\\{sid}\\App = v" for sid in (USER, OTHER_USER))


def test_with_two_users_nobody_is_guessed(bench: Bench) -> None:
    result = bench.explain(_two_users(bench), bench.log([HKCU_WRITE]))

    assert {row.explained for row in result.rows.values()} == {"no"}
    assert (result.result.user_sid, result.result.events.without_user) == (None, 1)
    assert "user_sid" not in result.meta
    assert result.codes == ["log_user_unknown"]
    message = result.notice("log_user_unknown")
    assert all(part in message for part in ("--user", USER, OTHER_USER))


@pytest.mark.parametrize("all_events", [False, True])
def test_a_user_the_log_names_even_in_a_read_is_not_hkcu(bench: Bench, all_events: bool) -> None:
    read = event("RegQueryValue", f"HKU\\{OTHER_USER.lower()}\\App\\w")

    result = bench.explain(_two_users(bench), bench.log([HKCU_WRITE, read]), all_events=all_events)

    assert {path: row.explained for path, row in result.rows.items()} == {MINE: "yes", THEIRS: "no"}
    assert (result.result.user_sid, result.codes) == (USER, [])


def test_a_read_before_the_snapshots_names_its_user_too(bench: Bench) -> None:
    early = write_pml(
        bench.folder / "early.pml",
        processes=PROCESSES,
        events=[_at(event("RegQueryValue", f"HKU\\{OTHER_USER}\\App\\w"), -1)],
        host="PC-ONE",
    )

    result = bench.explain(_two_users(bench), early, bench.log([HKCU_WRITE]))

    assert result.result.user_sid == USER


def test_when_the_log_names_every_user_none_is_left(bench: Bench) -> None:
    reads = [event("RegQueryValue", f"HKU\\{sid}\\App\\w") for sid in (USER, OTHER_USER)]

    result = bench.explain(_two_users(bench), bench.log([HKCU_WRITE, *reads]))

    assert (result.result.user_sid, result.result.events.without_user) == (None, 1)
    assert USER in result.notice("log_user_unknown")


@pytest.mark.parametrize("sid", [OTHER_USER, OTHER_USER.lower()])
def test_the_user_given_is_taken(bench: Bench, sid: str) -> None:
    shown = event("RegQueryValue", f"HKU\\{OTHER_USER}\\App\\w")

    result = bench.explain(_two_users(bench), bench.log([HKCU_WRITE, shown]), user_sid=sid)

    assert {path: row.explained for path, row in result.rows.items()} == {MINE: "no", THEIRS: "yes"}
    # The first user's hive changed as well, and this log holds no event in it.
    assert (result.result.user_sid, result.codes) == (OTHER_USER, ["log_root_unseen"])


def test_a_user_the_diff_does_not_hold_is_refused_before_the_logs_are_read(bench: Bench) -> None:
    def refuse(paths: Sequence[Path]) -> Any:
        raise AssertionError(paths)

    request = bench.request(_two_users(bench), bench.log([]), user_sid="S-1-5-21-9-9-9-1001")
    with pytest.raises(LogSelectionError) as caught:
        _use_case(open_logs=refuse)(request)

    assert all(sid in str(caught.value) for sid in ("S-1-5-21-9-9-9-1001", USER, OTHER_USER))
    assert not bench.output.exists()


def test_a_user_for_a_diff_without_user_hives_is_refused(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))

    with pytest.raises(LogSelectionError, match="no user"):
        bench.explain(diff, bench.log([]), user_sid=USER)


def test_hkcu_is_outside_a_diff_without_user_hives(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))

    result = bench.explain(diff, bench.log([HKCU_WRITE, write(A)])).result

    assert (result.events.outside_roots, result.events.without_user, result.notices) == (1, 0, ())


# --- which events count ---


def _at(spec: EventSpec, seconds: float) -> EventSpec:
    """*spec*, *seconds* after the old snapshot began."""
    return replace(spec, filetime=NEW_YEAR + round(seconds * SECOND))


def test_only_events_between_the_snapshots_count(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))
    moments = (-0.0000001, 0, 3600, 3600.000001)

    result = bench.explain(diff, bench.log([_at(write(A), moment) for moment in moments]))

    assert [row.causes for row in result.rows.values()] == [[f"{WRITE} x2"]]
    counts = result.result.events
    assert (counts.read, counts.outside_time, counts.changing) == (4, 2, 2)


def test_a_log_of_another_time_is_told(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))

    result = bench.explain(diff, bench.log([_at(write(A), 4000)]))

    assert result.codes == ["log_no_overlap"]


def test_events_elsewhere_are_counted_and_a_later_move_still_names_the_writer(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("z.txt")]), Side(files=[entry("a.txt"), entry("z.txt")]))
    outside = "C:\\other\\a.txt"
    log = bench.log([create(outside), event("ReadFile", outside), rename(outside, A), write("D:\\b.txt")])

    result = bench.explain(diff, log, all_events=True)

    assert result.rows[f"added {A}"] == Row("yes", ["app.exe CreateFile create", RENAME])
    assert result.result.events.outside_roots == 3


def test_the_old_place_of_a_folder_belongs_to_the_diff(bench: Bench) -> None:
    old = DiffFacts(os_path="C:\\before")
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]), old_facts=old)

    result = bench.explain(diff, bench.log([write("C:\\before\\x.txt"), write(A), write("C:\\other\\x.txt")]))

    assert result.result.events.outside_roots == 1


def test_hkcu_belongs_to_a_diff_with_a_user(bench: Bench) -> None:
    side = Side(registry={f"HKU\\{USER}": [key(1, "App")]})

    result = bench.explain(bench.diff(side, side), bench.log([HKCU_WRITE])).result

    assert (result.events.outside_roots, result.events.without_user, result.notices) == (0, 0, ())


def test_the_damaged_events_of_all_logs_are_counted(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))
    broken = _changed(write(A), details=b"")
    logs = [bench.log([broken, _at(write(A), 100 * number)], name=f"{number}.pml") for number in (1, 2)]

    assert bench.explain(diff, *logs).result.events.damaged == 2


def test_every_sort_of_event_is_counted(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))
    log = write_pml(
        bench.folder / "log.pml",
        processes=PROCESSES,
        events=[
            write(A),
            write_back(A),
            event("ReadFile", A),
            _changed(write(A), numbers=(3, 99, 0)),
            event("Thread Create", ""),
        ],
        host="PC-ONE",
    )

    result = bench.explain(diff, log)

    counts = result.result.events
    assert (counts.read, counts.changing, counts.write_back, counts.unknown) == (5, 2, 1, 1)
    assert "<Unknown>" in result.notice("log_unknown_operations")


def _changed(spec: EventSpec, **fields: Any) -> EventSpec:
    return replace(spec, **fields)


def test_a_damaged_event_is_left_out_and_told(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))
    log = bench.log([write(A), _changed(write(A), details=b"")])

    result = bench.explain(diff, log)

    assert (result.result.events.damaged, result.codes) == (1, ["log_damaged_events"])
    assert [row.causes for row in result.rows.values()] == [[WRITE]]


#: With the drive, the most names a path may have.
AT_THE_BOUND = "C:\\work" + "\\d" * 517 + "\\a.txt"
BEYOND = "C:\\work" + "\\d" * 518 + "\\a.txt"


@pytest.mark.parametrize("kind", ["pml", "csv"])
def test_a_path_of_the_most_names_is_followed_and_a_deeper_one_is_damaged(bench: Bench, kind: str) -> None:
    diff = bench.diff(
        Side(files=[entry("a.txt"), entry("b.txt")]),
        Side(files=[entry("a.txt", "b", changed_at=2), entry("b.txt", "b", changed_at=2)]),
    )
    beyond = [write(BEYOND), delete(BEYOND), rename(BEYOND, "C:\\work\\b.txt"), rename("C:\\work\\b.txt", BEYOND)]
    outside = [write(BEYOND.replace("work", "else")), event("ReadFile", BEYOND)]
    followed = [write(AT_THE_BOUND, by=BY_INDEXER), rename(AT_THE_BOUND, A)]

    events = [*beyond, *outside, *followed]
    result = bench.explain(diff, bench.log(events) if kind == "pml" else _csv(bench, events))

    assert result.rows == {
        f"modified {A}": Row("yes", ["indexer.exe WriteFile write", RENAME]),
        "modified C:\\work\\b.txt": Row("no", []),
    }
    assert result.notice("log_damaged_events") == "6 events could not be read and were left out"
    counts = result.result.events
    assert (counts.read, counts.damaged, counts.changing) == (8, 6, 2)


def test_a_change_whose_path_is_beyond_the_bound_is_not_explained(bench: Bench) -> None:
    deep = BEYOND.removeprefix("C:\\work\\").replace("\\", "/")
    diff = bench.diff(Side(files=[entry(deep)]), Side(files=[entry(deep, "b", changed_at=2)]))

    assert bench.explain(diff, bench.log([write(A)])).rows == {f"modified {BEYOND}": Row("no", [])}


def test_unknown_operations_are_named_up_to_a_limit(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))
    names = [f"Operation{number:03}" + "x" * 500 for number in range(150)]
    log = _csv(bench, [write(A), *(_changed(write(A), operation=name) for name in names)])

    result = bench.explain(diff, log)

    message = result.notice("log_unknown_operations")
    assert result.result.events.unknown == 150
    assert "150" in message
    assert (names[0][:20] in message, names[99][:20] in message, names[100][:20] in message) == (True, True, False)
    assert message.endswith(" and others")
    assert len(message) < 100 * 100


# --- the logs ---

_COLUMNS = ("Time of Day", "Process Name", "PID", "Operation", "Path", "Result", "Detail")


def _csv(bench: Bench, events: Sequence[EventSpec], name: str = "log.csv") -> Path:
    return write_csv_log(bench.folder / name, processes=PROCESSES, events=events, columns=_COLUMNS)


def test_a_csv_has_no_dates_so_every_event_counts(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))

    result = bench.explain(diff, _csv(bench, [_at(write(A), 90_000)]))

    assert [row.causes for row in result.rows.values()] == [[WRITE]]
    assert (result.codes, result.result.events.outside_time) == (["log_without_dates"], 0)


def test_the_same_number_in_two_logs_is_not_the_same_process(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))
    first = bench.log([write(A)], name="1.pml")
    second = write_pml(bench.folder / "2.pml", processes=PROCESSES[::-1], events=[_at(write(A), 1000)], host="PC-ONE")

    result = bench.explain(diff, second, first)

    assert [row.causes for row in result.rows.values()] == [[WRITE, "indexer.exe WriteFile write"]]
    assert result.result.events.read == 2


def test_a_process_in_two_files_of_a_recording_is_one_program(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))
    first = bench.log([write(A), write(A), _at(write(A, by=BY_INDEXER), 910)], name="1.pml")
    second = write_pml(
        bench.folder / "2.pml",
        processes=PROCESSES[::-1],
        events=[_at(write(A, by=2), 1000), _at(write(A, by=0), 1010)],
        host="PC-ONE",
    )

    result = bench.explain(diff, second, first)

    assert [row.causes for row in result.rows.values()] == [[f"{WRITE} x3", "indexer.exe WriteFile write x2"]]
    assert sorted(result.processes) == ["app.exe", "indexer.exe"]
    assert _times_of_causes(bench) == [("00:15:00", "00:16:40"), ("00:15:10", "00:16:50")]


def _times_of_causes(bench: Bench) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(bench.output)) as connection:
        times = connection.execute("SELECT first_time, last_time FROM causes ORDER BY cause_id").fetchall()
    return [(first[11:19], last[11:19]) for first, last in times]


@pytest.mark.parametrize(
    ("change", "programs"),
    [
        ({"started": "2026-01-01T00:16:00.0000000Z"}, 2),
        ({"image_path": "C:\\other\\app.exe"}, 2),
        ({"pid": 101}, 2),
        ({"name": "other.exe"}, 2),
        ({"command_line": ""}, 1),
        ({"started": "", "command_line": "app.exe --other"}, 2),
    ],
    ids=[
        "started later",
        "another program file",
        "another process id",
        "another name",
        "texts not read again",
        "no start time",
    ],
)
def test_which_processes_of_two_files_are_one(bench: Bench, change: dict[str, Any], programs: int) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))
    first = bench.log([write(A)], name="1.pml")
    second = write_pml(
        bench.folder / "2.pml", processes=[replace(APP, **change)], events=[_at(write(A), 1000)], host="PC-ONE"
    )

    assert len(bench.explain(diff, first, second).processes) == programs


def test_a_program_in_two_csv_logs_is_one(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))
    logs = [_csv(bench, [write(A, by=by)], f"{by}-{part}.csv") for part in range(2) for by in (0, 2)]

    result = bench.explain(diff, *logs)

    assert [row.causes for row in result.rows.values()] == [[f"{WRITE} x2", "indexer.exe WriteFile write x2"]]
    assert result.processes == ["app.exe", "indexer.exe"]


@pytest.mark.parametrize(
    ("host", "codes"),
    [("PC-ONE", []), ("pc-one.example.com", []), ("PC-TWO", ["log_other_host"])],
)
def test_a_log_of_another_computer_is_told(bench: Bench, host: str, codes: list[str]) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))

    assert bench.explain(diff, bench.log([write(A)], host=host)).codes == codes


def test_a_host_name_that_is_no_valid_unicode_is_kept_readable(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))

    result = bench.explain(diff, bench.log([write(A)], host=f"PC-{chr(0xD800)}"))

    assert "PC-\\ud800," in result.notice("log_other_host")


def test_a_long_host_name_is_compared_the_way_windows_shortens_it(bench: Bench) -> None:
    facts = DiffFacts(host="PC-WITH-A-VERY-LONG-NAME")
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]), facts)

    assert bench.explain(diff, bench.log([write(A)], host="PC-WITH-A-VERY-")).codes == []


def test_a_log_that_changes_nothing_is_told_with_its_size(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))

    result = bench.explain(diff, bench.log([event("ReadFile", A)] * 7))

    assert result.codes == ["log_no_events"]
    assert "7" in result.notice("log_no_events")


def test_changes_at_another_time_are_not_denied(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))

    result = bench.explain(diff, bench.log([event("ReadFile", A), _at(write(A), 9000)]))

    assert result.notice("log_no_events").endswith(" changes anything between the two snapshots")


def test_a_diff_of_a_mounted_disk_is_told(bench: Bench) -> None:
    facts = DiffFacts(os_path="/mnt/disk")
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]), facts)

    assert "log_no_windows_root" in bench.explain(diff, bench.log([write(A)])).codes


@pytest.mark.parametrize("os_path", ["\\\\server\\share", "C:\\"])
def test_a_share_and_a_drive_are_windows_paths(bench: Bench, os_path: str) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]), DiffFacts(os_path=os_path))
    path = os_path.rstrip("\\") + "\\a.txt"

    result = bench.explain(diff, bench.log([write(path)]))

    assert (result.codes, [row.explained for row in result.rows.values()]) == ([], ["yes"])


# --- a root the log names differently ---


def _changed_files(bench: Bench, os_path: str) -> Path:
    return bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]), DiffFacts(os_path=os_path))


def _hives(labels: Sequence[str], data: bytes) -> dict[str, Any]:
    return {label: [key(1, "App"), value(1, "v", data)] for label in labels}


def _changed_hives(bench: Bench, *labels: str) -> Path:
    return bench.diff(Side(registry=_hives(labels, b"1")), Side(registry=_hives(labels, b"2")))


@pytest.mark.parametrize(
    ("os_path", "logged"),
    [
        ("C:\\Users\\ALEXAN~1\\AppData\\Local\\Temp", "C:\\Users\\alexandra\\AppData\\Local\\Temp\\a.txt"),
        ("Z:\\", "\\\\srv\\share\\a.txt"),
        ("C:\\work", "C:\\work2\\a.txt"),
    ],
    ids=["short name", "mapped drive", "a longer name"],
)
def test_a_folder_the_log_never_names_is_told(bench: Bench, os_path: str, logged: str) -> None:
    result = bench.explain(_changed_files(bench, os_path), bench.log([write(logged)]))

    assert [row.explained for row in result.rows.values()] == ["no"]
    assert result.codes == ["log_root_unseen"]
    message = result.notice("log_root_unseen")
    assert f"lies in {os_path} where the diff has changes; " in message
    assert all(part in message for part in ("short name", "mapped drive", "hive file", "filtered"))
    assert json.loads(result.meta["notices"]) == [{"code": "log_root_unseen", "message": message}]


@pytest.mark.parametrize(
    ("label", "logged"),
    [
        ("SOFTWARE", "HKLM\\SOFTWARE\\App\\v"),
        ("HKU\\alice", "HKCU\\App\\v"),
        (f"HKU\\{USER}_Classes", "HKCU\\Software\\Classes\\App\\v"),
    ],
    ids=["hive file", "name for a SID", "only the classes"],
)
def test_a_hive_the_log_never_names_is_told(bench: Bench, label: str, logged: str) -> None:
    result = bench.explain(_changed_hives(bench, label), bench.log([event("RegSetValue", logged)]))

    assert [row.explained for row in result.rows.values()] == ["no"]
    assert result.codes == ["log_root_unseen"]
    assert f"lies in {label} where" in result.notice("log_root_unseen")


def test_of_many_unseen_roots_the_first_are_named(bench: Bench) -> None:
    labels = [f"HIVE{number}" for number in range(5)]

    result = bench.explain(_changed_hives(bench, *labels), bench.log([write(A)]))

    message = result.notice("log_root_unseen")
    assert "lies in 5 places where the diff has changes: HIVE0, HIVE1, HIVE2 and 2 more; " in message


@pytest.mark.parametrize("logged", ["C:\\old\\b.txt", "D:\\new\\b.txt", "E:\\b.txt"])
def test_a_root_that_moved_is_looked_for_at_both_places(bench: Bench, logged: str) -> None:
    diff = bench.diff(
        Side(files=[entry("a.txt")]),
        Side(files=[entry("a.txt", "b")]),
        DiffFacts(os_path="D:\\new"),
        old_facts=DiffFacts(os_path="C:\\old"),
    )

    result = bench.explain(diff, bench.log([write(logged)]))

    if logged.startswith("E:"):
        assert "lies in D:\\new where" in result.notice("log_root_unseen")
    else:
        assert result.codes == []


ELSEWHERE = write("C:\\other\\b.txt")


@pytest.mark.parametrize(
    "seen",
    [
        event("ReadFile", A),
        event("CreateFile", "c:\\WORK", result="ACCESS DENIED"),
        rename("C:\\other\\x", "C:\\work\\x"),
        event("ReadFile", "C:\\work" + "\\d" * 600),
    ],
    ids=["read", "failed at the root", "new name", "too deep"],
)
def test_an_event_of_any_kind_shows_that_the_log_names_the_root(bench: Bench, seen: EventSpec) -> None:
    result = bench.explain(_changed_files(bench, "C:\\work"), bench.log([ELSEWHERE, seen]))

    assert "log_root_unseen" not in result.codes


def test_an_unknown_operation_shows_that_the_log_names_the_root(bench: Bench) -> None:
    log = _csv(bench, [ELSEWHERE, event("NoSuchOperation", A)], "log.csv")

    result = bench.explain(_changed_files(bench, "C:\\work"), log)

    assert result.codes == ["log_without_dates", "log_unknown_operations"]


def test_an_event_at_another_time_shows_that_the_log_names_the_root(bench: Bench) -> None:
    result = bench.explain(_changed_files(bench, "C:\\work"), bench.log([_at(write(A), 9000), ELSEWHERE]))

    assert (result.codes, result.result.events.outside_time) == ([], 1)


def test_a_root_without_changes_is_not_missed(bench: Bench) -> None:
    registry = _hives(["HKLM\\SOFTWARE"], b"1")
    diff = bench.diff(
        Side(files=[entry("a.txt")], registry=registry), Side(files=[entry("a.txt", "b")], registry=registry)
    )

    assert bench.explain(diff, bench.log([write(A)])).codes == []


@pytest.mark.parametrize(
    ("label", "logged"),
    [
        ("HKLM\\SYSTEM\\ControlSet001", "HKLM\\System\\CurrentControlSet\\App\\v"),
        ("HKU\\.DEFAULT", "HKU\\S-1-5-18\\App\\v"),
        (f"HKU\\{USER}", "HKCU\\App\\v"),
    ],
)
def test_a_hive_the_log_calls_by_another_known_name_is_not_missed(bench: Bench, label: str, logged: str) -> None:
    result = bench.explain(_changed_hives(bench, label), bench.log([event("RegSetValue", logged)]))

    assert ([row.explained for row in result.rows.values()], result.codes) == (["yes"], [])


def test_the_hive_of_the_only_user_is_told_when_the_log_never_names_hkcu(bench: Bench) -> None:
    result = bench.explain(_changed_hives(bench, f"HKU\\{USER}"), bench.log([write(A)]))

    assert (result.result.user_sid, result.codes) == (USER, ["log_root_unseen"])


def test_the_classes_of_the_user_are_not_missed(bench: Bench) -> None:
    diff = _changed_hives(bench, f"HKU\\{USER}", f"HKU\\{USER}_Classes")

    assert bench.explain(diff, bench.log([event("RegSetValue", "HKCU\\Software\\Classes\\App\\v")])).codes == []


def test_the_question_who_hkcu_is_stands_for_the_hives_of_those_users(bench: Bench) -> None:
    diff = _changed_hives(bench, f"HKU\\{USER}", f"HKU\\{USER}_Classes", f"HKU\\{OTHER_USER}", "SOFTWARE")

    result = bench.explain(diff, bench.log([HKCU_WRITE]))

    assert result.codes == ["log_user_unknown", "log_root_unseen"]
    assert "lies in SOFTWARE where" in result.notice("log_root_unseen")


@pytest.mark.parametrize(
    ("events", "code"),
    [([_at(write("C:\\b"), 9000)], "log_no_overlap"), ([event("ReadFile", "C:\\b")], "log_no_events")],
)
def test_a_log_that_holds_nothing_of_use_is_told_once(bench: Bench, events: list[EventSpec], code: str) -> None:
    assert bench.explain(_changed_files(bench, "Z:\\"), bench.log(events)).codes == [code]


def test_folders_without_a_windows_path_are_told_once_and_hives_apart(bench: Bench) -> None:
    diff = bench.diff(
        Side(files=[entry("a.txt")], registry=_hives(["SOFTWARE"], b"1")),
        Side(files=[entry("a.txt", "b")], registry=_hives(["SOFTWARE"], b"2")),
        DiffFacts(os_path="/mnt/disk"),
    )

    result = bench.explain(diff, bench.log([write(A)]))

    assert result.codes == ["log_no_windows_root", "log_root_unseen"]
    assert "lies in SOFTWARE where" in result.notice("log_root_unseen")


# --- what is left behind ---


def _use_case(**ports: Any) -> ExplainChanges:
    real: dict[str, Any] = {
        "open_changes": open_changes,
        "open_logs": open_logs,
        "open_trace": open_trace,
        "write_result": write_procmon,
        "clock": time.monotonic,
    }
    return functools.partial(explain_changes, ports=ProcmonPorts(**(real | ports)))


class _Interrupted:
    """A log whose reading is stopped after its first item."""

    host = None
    first_time_ns = None
    read = 1
    damaged = 0

    def __init__(self, real: LogSource, error: BaseException, seen: Callable[[], None]) -> None:
        self._real, self._error, self._seen = real, error, seen

    def items(self) -> Iterator[ProcessSeen | LogEvent]:
        items = self._real.items()
        yield next(items)
        yield next(items)
        self._seen()
        raise self._error

    def close(self) -> None:
        self._real.close()


@pytest.mark.parametrize("error", [KeyboardInterrupt(), LogFormatError("log.pml: damaged")])
@pytest.mark.parametrize("kept", [None, b"an earlier result"])
def test_a_run_that_ends_early_leaves_nothing_new(bench: Bench, error: BaseException, kept: bytes | None) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))
    log = bench.log([write(A)] * 3)
    if kept is not None:
        bench.output.write_bytes(kept)
    before = sorted(bench.folder.iterdir())
    during: list[Path] = []

    @contextmanager
    def interrupted(paths: Sequence[Path]) -> Generator[Sequence[LogSource]]:
        with open_logs(paths) as logs:
            yield [_Interrupted(logs[0], error, lambda: during.extend(bench.folder.iterdir()))]

    with pytest.raises(type(error)):
        _use_case(open_logs=interrupted)(bench.request(diff, log, force=True))

    assert len(during) == len(before) + 2
    assert sorted(bench.folder.iterdir()) == before
    assert kept is None or bench.output.read_bytes() == kept


def _leftover(bench: Bench, digit: str) -> Path:
    partial = bench.output.with_name(f"{bench.output.name}.{digit * 16}.partial")
    partial.write_bytes(b"half a result")
    return partial


def test_files_of_killed_runs_beside_the_output_are_named_and_kept(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))
    left = [_leftover(bench, digit) for digit in "ab"]

    result = bench.explain(diff, bench.log([write(A)]))

    assert result.codes == ["leftover_partials"]
    message = result.notice("leftover_partials")
    assert message.startswith("2 partial files of this output lie beside it")
    assert all(str(path) in message and path.read_bytes() == b"half a result" for path in left)
    assert "partial" not in result.meta["notices"]


def test_the_partial_file_of_another_output_is_no_leftover(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))
    _leftover(bench, "a").rename(bench.folder / f"other.sdproc.{'a' * 16}.partial")

    assert bench.explain(diff, bench.log([write(A)])).codes == []


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no mode that lets a folder be written but not listed")
def test_a_folder_that_cannot_be_searched_for_leftovers_is_told(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))
    log = bench.log([write(A)])
    closed = bench.folder / "closed"
    closed.mkdir()
    closed.chmod(0o300)
    if os.access(closed, os.R_OK):
        pytest.skip("this user lists every folder")
    try:
        result = _use_case()(replace(bench.request(diff, log), output=closed / "result.sdproc"))
    finally:
        closed.chmod(0o700)

    assert [notice.code for notice in result.notices] == ["leftover_partials"]
    told = "could not be searched for partial files that earlier runs left (PermissionError)"
    assert told in result.notices[0].message


def test_a_run_that_ends_well_leaves_the_result_alone(bench: Bench) -> None:
    bench.one_file(write(A))

    assert sorted(path.name for path in bench.folder.iterdir()) == ["changes.sddiff", "log.pml", "result.sdproc"]


def test_a_refused_log_leaves_nothing(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))
    log = bench.folder / "log.pml"
    log.write_bytes(b"PML_ and no more")

    with pytest.raises(LogFormatError):
        bench.explain(diff, log)

    assert sorted(path.name for path in bench.folder.iterdir()) == ["changes.sddiff", "log.pml"]


def test_an_output_that_exists_is_refused_without_force(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))
    bench.output.write_bytes(b"mine")

    with pytest.raises(OutputExistsError):
        bench.explain(diff, bench.log([write(A)]))

    assert bench.output.read_bytes() == b"mine"
    assert bench.explain(diff, bench.folder / "log.pml", force=True).result.changes == 1


def _other_case(path: Path) -> Path:
    if sys.platform != "win32":
        pytest.skip("only a file system that ignores case finds the file")
    return path.with_name(path.name.upper())


def _through_a_link(path: Path) -> Path:
    link = path.with_name("link")
    try:
        link.symlink_to(path)
    except OSError:
        pytest.skip("this user may not make symbolic links")
    return link


def _second_name(path: Path) -> Path:
    path.with_name("second").hardlink_to(path)
    return path.with_name("second")


def _with_a_detour(path: Path) -> Path:
    (path.parent / "sub").mkdir()
    return path.parent / "sub" / ".." / path.name


@pytest.mark.parametrize("spelled", [Path, _with_a_detour, _through_a_link, _second_name, _other_case])
@pytest.mark.parametrize("source", ["changes.sddiff", "log.pml", "other.pml"])
def test_an_output_that_is_an_input_is_refused(bench: Bench, spelled: Callable[[Path], Path], source: str) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))
    logs = [bench.log([write(A)]), bench.log([write(A)], name="other.pml")]
    content = (bench.folder / source).read_bytes()
    output = spelled(bench.folder / source)

    with pytest.raises(StoreAccessError, match="one of the inputs"):
        _use_case()(_changed_request(bench, diff, logs, output))

    assert (bench.folder / source).read_bytes() == content


def _changed_request(bench: Bench, diff: Path, logs: Sequence[Path], output: Path) -> Any:
    return replace(bench.request(diff, *logs, force=True), output=output)


def test_the_diff_is_only_read(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))
    content = diff.read_bytes()

    bench.explain(diff, bench.log([write(A)]))

    assert diff.read_bytes() == content


def test_the_progress_comes_every_five_seconds_over_all_logs(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))
    first, second = (bench.log([_at(write(A), at)] * 8, name=f"{at}.pml") for at in (1, 2))
    seconds = iter(range(1000))
    told: list[int] = []

    def tell(events_read: int) -> None:
        told.append(events_read)

    _use_case(clock=lambda: float(next(seconds)))(bench.request(diff, first, second), progress=tell)

    # The clock moves on one second with every event.
    assert told == [5, 10, 15]


def test_only_processes_that_caused_something_are_kept(bench: Bench) -> None:
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b")]))

    result = bench.explain(diff, bench.log([write(A), event("ReadFile", A, by=BY_INDEXER)]))

    assert result.processes == ["app.exe"]
    content = bench.output.read_bytes()
    assert (APP.command_line.encode() in content, b"hunter2" in content) == (True, False)
