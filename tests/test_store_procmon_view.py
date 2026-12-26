"""The view of a ``.sdproc`` file: one row per change and cause, filtered as asked, damage refused."""

from __future__ import annotations

import sqlite3
import sys
from contextlib import closing
from typing import TYPE_CHECKING

import pytest
from open_files import is_open_here
from pml_writer import APP
from procmon_bench import Bench, Side, entry, write
from procmon_result import FIRST, INDEXER, LAST, Change, act, damage, write_result, written_by
from rss_probe import run_and_measure

from sysdelta.adapters.store.procmon_view import SELECT_CAUSES
from sysdelta.adapters.store.view import open_procmon_result, open_store
from sysdelta.application.models import PROCMON_COLUMNS, ProgramTotals, RowQuery
from sysdelta.domain.enums import ChangeEffect, DiffCategory, Explained, IncludeGroup, StoreKind
from sysdelta.domain.errors import SchemaVersionError, StoreFormatError, SysdeltaError
from sysdelta.domain.procmon import LogProcess

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

NOISE, VOLATILE, SELF = IncludeGroup.NOISE, IncludeGroup.VOLATILE, IncludeGroup.SELF
EVERY_GROUP = frozenset({NOISE, VOLATILE, SELF})


@pytest.fixture
def result(tmp_path: Path) -> Path:
    return write_result(tmp_path / "r.sdproc")


def _rows(path: Path, query: RowQuery) -> list[Mapping[str, object]]:
    with closing(open_store(path)) as view:
        return list(view.rows(query))


def _named(path: Path, query: RowQuery) -> list[tuple[str, object]]:
    r"""The last part of each row's path and the program beside it."""
    return [(str(row["path"]).rpartition("\\")[2], row["process"]) for row in _rows(path, query)]


@pytest.mark.os_agnostic
def test_the_columns_are_the_pinned_ones(result: Path) -> None:
    assert PROCMON_COLUMNS == (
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
    assert all(tuple(row) == PROCMON_COLUMNS for row in _rows(result, RowQuery(all_rows=True)))


@pytest.mark.os_agnostic
def test_the_kind_is_read_from_the_file(tmp_path: Path) -> None:
    with closing(open_store(write_result(tmp_path / "r.sdsnap"))) as view:
        assert view.kind is StoreKind.PROCMON


@pytest.mark.os_agnostic
def test_a_row_holds_the_change_its_cause_and_the_program(result: Path) -> None:
    written, touched, unexplained = _rows(result, RowQuery(categories=frozenset({DiffCategory.MODIFIED})))

    change = ("work", "C:\\work\\a.txt", None, "modified", 0, 0, "yes")
    app = ("app.exe", 100, "C:\\work\\app.exe", "PC-ONE\\user", '"C:\\work\\app.exe" --run')
    indexer = ("indexer.exe", 200, INDEXER.image_path, INDEXER.user, "indexer.exe --key hunter2")
    assert tuple(written.values()) == (*change, *app, "WriteFile", "write", 3, FIRST, LAST, 0, None)
    done = ("SetBasicInformationFile", "metadata", 1, FIRST, LAST, 1, "C:\\old -> C:\\work")
    assert tuple(touched.values()) == (*change, *indexer, *done)
    assert tuple(unexplained.values()) == ("work", "C:\\work\\b.txt", None, "modified", 0, 0, "no", *[None] * 12)


@pytest.mark.os_agnostic
def test_a_program_without_a_process_id_has_none(tmp_path: Path) -> None:
    nameless = {1: type(APP)(name="app.exe", pid=None)}
    path = write_result(tmp_path / "r.sdproc", [Change(number=1, path="C:\\work\\a", acts=[written_by(1)])], nameless)

    (row,) = _rows(path, RowQuery())

    assert (row["process"], row["pid"], row["user"], row["command_line"]) == ("app.exe", None, "", "")


@pytest.mark.os_agnostic
def test_rows_come_by_change_then_by_cause(tmp_path: Path) -> None:
    changes = [
        Change(number=2, path="C:\\work\\second", acts=[written_by(2), written_by(1)]),
        Change(number=1, path="C:\\work\\first", acts=[written_by(1)]),
    ]

    path = write_result(tmp_path / "r.sdproc", changes)

    assert _named(path, RowQuery()) == [("first", "app.exe"), ("second", "indexer.exe"), ("second", "app.exe")]


@pytest.mark.os_agnostic
def test_each_row_comes_with_the_numbers_of_its_change_and_its_program(tmp_path: Path) -> None:
    """Two programs, or two changes, can read the same; their numbers tell them apart."""
    twins = {number: LogProcess(name="app.exe", pid=None) for number in (3, 8)}
    changes = [
        Change(number=5, path="C:\\work\\a", acts=[written_by(3), written_by(8)]),
        Change(number=6, path="C:\\work\\a", explained=Explained.NO),
    ]
    path = write_result(tmp_path / "r.sdproc", changes, twins)

    with closing(open_procmon_result(path)) as view:
        causes = list(view.causes(RowQuery()))
        rows = list(view.rows(RowQuery()))

    assert [(cause.change_id, cause.process_id) for cause in causes] == [(5, 3), (5, 8), (6, None)]
    assert [cause.row for cause in causes] == rows


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("include", "expected"),
    [
        (frozenset[IncludeGroup](), [("app.exe", 100, 2, 4), ("indexer.exe", 200, 1, 1)]),
        (frozenset({VOLATILE}), [("app.exe", 100, 3, 5), ("indexer.exe", 200, 1, 1)]),
        (EVERY_GROUP, [("app.exe", 100, 3, 5), ("indexer.exe", 200, 1, 1)]),
    ],
)
def test_the_programs_count_what_they_did_to_the_visible_changes(
    result: Path, include: frozenset[IncludeGroup], expected: list[tuple[str, int, int, int]]
) -> None:
    """What ``indexer.exe`` read of a change nobody explains is not a change it made."""
    with closing(open_procmon_result(result)) as view:
        assert list(view.programs(include)) == [
            ProgramTotals(name=name, pid=pid, changes=changes, events=events) for name, pid, changes, events in expected
        ]


@pytest.mark.os_agnostic
def test_the_programs_do_not_count_what_changed_nothing(tmp_path: Path) -> None:
    """Every effect but a read and a failed attempt counts, those that only could have made the change too."""
    effects = tuple(ChangeEffect)
    acts = [act(number, "x", effect) for number, effect in enumerate(effects, 1)]
    acts.append(act(1, "x", ChangeEffect.READ, events=5))
    programs = {number: LogProcess(name="p", pid=number) for number in range(1, len(effects) + 1)}
    path = write_result(tmp_path / "r.sdproc", [Change(number=1, path="C:\\work\\a", acts=acts)], programs)

    with closing(open_procmon_result(path)) as view:
        listed = [(program.pid, program.events) for program in view.programs(frozenset())]

    passive = {ChangeEffect.READ, ChangeEffect.FAILED}
    assert listed == [(number, 1) for number, effect in enumerate(effects, 1) if effect not in passive]


@pytest.mark.os_agnostic
def test_the_programs_come_by_changes_then_events_then_number(tmp_path: Path) -> None:
    """Program 4 did one change twice, which is one change; possible changes count."""
    programs = {number: LogProcess(name="p", pid=number) for number in (1, 2, 3, 4)}
    changes = [
        Change(number=1, path="C:\\work\\a", acts=[written_by(4), written_by(4), written_by(1), written_by(2)]),
        Change(number=2, path="C:\\work\\b", acts=[written_by(3)], explained=Explained.POSSIBLE),
        Change(number=3, path="C:\\work\\c", acts=[written_by(3)]),
    ]
    path = write_result(tmp_path / "r.sdproc", changes, programs)

    with closing(open_procmon_result(path)) as view:
        listed = [(program.pid, program.changes, program.events) for program in view.programs(frozenset())]

    assert listed == [(3, 2, 2), (4, 1, 2), (1, 1, 1), (2, 1, 1)]


@pytest.mark.os_agnostic
def test_only_a_result_opens_as_one(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b", changed_at=2)]))

    with pytest.raises(StoreFormatError, match="not a result of procmon"):
        open_procmon_result(diff)

    assert not is_open_here(diff)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("statement", "named"),
    [
        ("DELETE FROM processes WHERE process_id = 2", "process 2"),
        ("UPDATE processes SET name = X'07' WHERE process_id = 2", "name"),
        ("UPDATE processes SET pid = 'x' WHERE process_id = 2", "pid"),
        ("UPDATE causes SET events = 'x' WHERE process_id = 2", "events"),
        ("UPDATE causes SET events = 9223372036854775807 WHERE process_id = 1", "integer overflow"),
    ],
)
def test_a_damaged_program_is_refused(result: Path, statement: str, named: str) -> None:
    damage(result, statement)

    with closing(open_procmon_result(result)) as view, pytest.raises(SysdeltaError, match=named):
        list(view.programs(EVERY_GROUP))


A_BY_APP, A_BY_INDEXER, B = ("a.txt", "app.exe"), ("a.txt", "indexer.exe"), ("b.txt", None)
NOISY, CACHED, D = ("noisy.txt", None), ("c.txt", "app.exe"), ("d.txt", "indexer.exe")
VALUE, OWN = ("App", "app.exe"), ("before.sdsnap", None)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        pytest.param(RowQuery(), [A_BY_APP, A_BY_INDEXER, B, D, VALUE], id="none"),
        pytest.param(RowQuery(include=frozenset({NOISE})), [A_BY_APP, A_BY_INDEXER, B, NOISY, D, VALUE], id="noise"),
        pytest.param(
            RowQuery(include=frozenset({VOLATILE})), [A_BY_APP, A_BY_INDEXER, B, CACHED, D, VALUE], id="volatile"
        ),
        pytest.param(RowQuery(include=frozenset({SELF})), [A_BY_APP, A_BY_INDEXER, B, D, VALUE, OWN], id="self"),
        pytest.param(RowQuery(categories=frozenset({DiffCategory.DELETED})), [D], id="category"),
        pytest.param(RowQuery(categories=frozenset({DiffCategory.ADDED})), [], id="hidden category"),
        pytest.param(
            RowQuery(categories=frozenset({DiffCategory.ADDED}), include=EVERY_GROUP),
            [CACHED],
            id="category and include",
        ),
        pytest.param(RowQuery(path_glob="c:/WORK/?.txt"), [A_BY_APP, A_BY_INDEXER, B, D], id="path"),
        pytest.param(RowQuery(process="app.exe"), [A_BY_APP, VALUE], id="process"),
        pytest.param(RowQuery(process="APP.exe"), [A_BY_APP, VALUE], id="process in another case"),
        pytest.param(RowQuery(process="app"), [], id="part of a process"),
        pytest.param(RowQuery(process="*"), [], id="process is no pattern"),
        pytest.param(RowQuery(process=""), [], id="empty process"),
        pytest.param(
            RowQuery(process="app.exe", include=EVERY_GROUP), [A_BY_APP, CACHED, VALUE], id="process and include"
        ),
        pytest.param(RowQuery(unexplained=True), [B, D], id="unexplained"),
        pytest.param(RowQuery(unexplained=True, include=EVERY_GROUP), [B, NOISY, D, OWN], id="unexplained and include"),
        pytest.param(RowQuery(unexplained=True, process="indexer.exe"), [D], id="unexplained and process"),
        pytest.param(
            RowQuery(all_rows=True, unexplained=True, process="none.exe", path_glob="x"),
            [A_BY_APP, A_BY_INDEXER, B, NOISY, CACHED, D, VALUE, OWN],
            id="all rows",
        ),
    ],
)
def test_a_query_keeps_its_rows(result: Path, query: RowQuery, expected: list[tuple[str, object]]) -> None:
    assert _named(result, query) == expected


@pytest.mark.os_agnostic
def test_a_program_whose_name_has_upper_case_letters_is_found(tmp_path: Path) -> None:
    path = write_result(
        tmp_path / "r.sdproc",
        [Change(number=1, path="C:\\work\\a", acts=[written_by(1)])],
        {1: LogProcess(name="App.EXE", pid=7)},
    )

    assert [row["process"] for row in _rows(path, RowQuery(process="app.exe"))] == ["App.EXE"]


@pytest.mark.os_agnostic
def test_what_is_only_possible_is_not_unexplained(tmp_path: Path) -> None:
    change = Change(number=1, path="C:\\work\\a", explained=Explained.POSSIBLE, acts=[written_by(1)])
    path = write_result(tmp_path / "r.sdproc", [change])

    assert _rows(path, RowQuery(unexplained=True)) == []
    assert [row["explained"] for row in _rows(path, RowQuery())] == ["possible"]


@pytest.mark.os_agnostic
def test_the_result_of_a_run_reads_back(tmp_path: Path) -> None:
    """The rows come from the match itself here, not from a test's list."""
    bench = Bench(tmp_path)
    names = ("a.txt", "b.txt")
    old, new = (Side(files=[entry(name, text, changed_at=at) for name in names]) for text, at in (("a", 1), ("b", 2)))
    bench.explain(bench.diff(old, new), bench.log([write("C:\\work\\a.txt")] * 3))

    rows = _rows(bench.output, RowQuery())

    assert [(row["path"], row["explained"], row["process"], row["events"]) for row in rows] == [
        ("C:\\work\\a.txt", "yes", APP.name, 3),
        ("C:\\work\\b.txt", "no", None, None),
    ]


# --- damage ---


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("table", "column", "value", "named"),
    [
        ("changes", "root", "x'01'", "root is not text"),
        ("changes", "path", "x'01'", "path is not text"),
        ("changes", "value_name", "x'01'", "value_name is not text"),
        ("changes", "category", "'other'", "unknown category 'other'"),
        ("changes", "noise", "'yes'", "noise is not 0 or 1"),
        ("changes", "volatile", "2", "volatile is not 0 or 1"),
        ("changes", "explained", "'maybe'", "unknown explained 'maybe'"),
        ("changes", "explained", "x'01'", "explained is not text"),
        ("processes", "name", "x'01'", "process is not text"),
        ("processes", "pid", "'x'", "pid is not an integer"),
        ("processes", "image_path", "x'01'", "image_path is not text"),
        ("processes", "user", "x'01'", "user is not text"),
        ("processes", "command_line", "x'01'", "command_line is not text"),
        ("causes", "operation", "x'01'", "operation is not text"),
        ("causes", "effect", "'other'", "unknown effect 'other'"),
        ("causes", "events", "1.5", "events is not an integer"),
        ("causes", "first_time", "x'01'", "first_time is not text"),
        ("causes", "last_time", "x'01'", "last_time is not text"),
        ("causes", "earlier", "2", "earlier is not 0 or 1"),
        ("causes", "via", "x'01'", "via is not text"),
        ("roots", "case_insensitive", "'x'", "case_insensitive is not 0 or 1"),
    ],
)
def test_every_column_is_checked(result: Path, table: str, column: str, value: str, named: str) -> None:
    damage(result, f"UPDATE {table} SET {column} = {value}")  # noqa: S608 - fixed test literals

    with closing(open_store(result)) as view, pytest.raises(StoreFormatError) as caught:
        list(view.rows(RowQuery()))

    assert str(caught.value) == f"{result}: invalid change row: {named}"
    assert not is_open_here(result)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("statement", "named"),
    [
        ("DELETE FROM roots WHERE label = 'work'", "root 'work' has no roots row"),
        ("DELETE FROM processes WHERE process_id = 2", "process 2 has no processes row"),
        ("DELETE FROM causes WHERE change_id = 6", "explained is 'yes' but no cause is listed"),
        ("DELETE FROM changes WHERE change_id = 1", "2 of the causes belong to no change"),
    ],
)
def test_a_row_whose_partner_is_gone_is_refused(result: Path, statement: str, named: str) -> None:
    """Left out without a word, or shown as not explained, it would be a wrong answer."""
    damage(result, statement)

    with closing(open_store(result)) as view, pytest.raises(StoreFormatError) as caught:
        list(view.rows(RowQuery()))

    assert str(caught.value) == f"{result}: invalid change row: {named}"


@pytest.mark.os_agnostic
@pytest.mark.parametrize("table", ["changes", "causes", "processes", "roots"])
def test_a_missing_table_is_a_store_error(result: Path, table: str) -> None:
    damage(result, f"DROP TABLE {table}")

    with closing(open_store(result)) as view, pytest.raises(Exception, match=table) as caught:
        list(view.rows(RowQuery()))

    assert type(caught.value).__name__ == "StoreAccessError"


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("version", "advice"), [(0, "run sysdelta procmon again"), (2, "upgrade sysdelta to read it")])
def test_another_version_is_refused_and_the_file_is_closed(result: Path, version: int, advice: str) -> None:
    damage(result, f"PRAGMA user_version = {version}")

    with pytest.raises(SchemaVersionError) as caught:
        open_store(result)

    assert str(caught.value) == (
        f"{result}: procmon result schema version {version} is not supported (this release reads version 1); {advice}"
    )
    assert not is_open_here(result)


@pytest.mark.os_agnostic
def test_a_foreign_database_is_told_the_three_kinds(tmp_path: Path) -> None:
    path = tmp_path / "other.db"
    damage(path, "CREATE TABLE t (x)")

    with pytest.raises(StoreFormatError) as caught:
        open_store(path)

    assert str(caught.value) == (
        f"{path}: not a sysdelta store (neither a snapshot nor a diff nor a result of procmon)"
    )


@pytest.mark.os_agnostic
def test_closing_the_view_ends_a_reading_half_way(result: Path) -> None:
    view = open_store(result)
    reading = view.rows(RowQuery())
    next(reading)

    view.close()

    assert list(reading) == []
    assert not is_open_here(result)


# --- memory ---


@pytest.mark.os_agnostic
def test_the_rows_are_not_sorted_in_memory(result: Path) -> None:
    with closing(sqlite3.connect(result)) as connection:
        plan = [row[3] for row in connection.execute(f"EXPLAIN QUERY PLAN {SELECT_CAUSES}")]

    assert plan[0] == "SCAN changes"
    assert not [step for step in plan if "TEMP B-TREE" in step], plan


_PROGRAM = """
import sys
from pathlib import Path

from sysdelta.adapters.store.export import export_store
from sysdelta.adapters.store.view import open_store
from sysdelta.application.models import RowQuery
from sysdelta.domain.enums import ExportFormat

source = Path(sys.argv[1])
view = open_store(source)
shown = sum(1 for _ in view.rows(RowQuery()))
view.close()
done = export_store(source, source.with_suffix(".csv"), fmt=ExportFormat.CSV, force=False)
sys.exit(0 if shown == done.rows == int(sys.argv[2]) else 3)
"""


@pytest.mark.os_posix
def test_memory_does_not_grow_with_the_changes_or_the_causes(tmp_path: Path) -> None:
    peaks: list[int] = []
    for count in (2_000, 16_000):
        folder = tmp_path / str(count)
        folder.mkdir()
        many = Change(number=1, path="C:\\work\\a", acts=[written_by(1, via="x" * 1000)] * count)
        others = (Change(number=n, path=f"C:\\work\\{n}{'x' * 200}", explained=Explained.NO) for n in range(2, count))
        path = write_result(folder / "r.sdproc", (change for part in ([many], others) for change in part))
        code, peak = run_and_measure([sys.executable, "-c", _PROGRAM, str(path), str(2 * count - 2)])
        assert code == 0
        peaks.append(peak)

    # The larger file is over 20 MB; the page cache of a reader is the same for both.
    assert peaks[1] <= peaks[0] + 8 * 1024 * 1024, peaks
