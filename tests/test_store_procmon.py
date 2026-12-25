"""The file that says who made each change: what it holds, who may read it, and what its making costs."""

from __future__ import annotations

import json
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from open_files import is_open_here
from pml_writer import APP, NEW_YEAR, write_pml
from procmon_bench import (
    BY_INDEXER,
    SECOND,
    USER,
    Bench,
    DiffFacts,
    Side,
    entry,
    event,
    write,
)
from registry_factory import key, value
from rss_probe import run_and_measure

from sysdelta.adapters.store.changes import open_changes
from sysdelta.adapters.store.procmon import (
    PROCMON_APPLICATION_ID,
    PROCMON_SCHEMA_VERSION,
    open_trace,
    write_procmon,
)
from sysdelta.adapters.store.snapshot import create_snapshot
from sysdelta.domain.errors import SchemaVersionError, StoreAccessError, StoreFormatError

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from sysdelta.application.models import ProcmonResult
    from sysdelta.application.ports import ProcmonSink

A = "C:\\work\\a.txt"


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    return Bench(tmp_path)


def _changed_file(bench: Bench, facts: DiffFacts | None = None) -> Path:
    return bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b", changed_at=2)]), facts)


def _rows(path: Path, table: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute(f"SELECT * FROM {table}").fetchall()  # noqa: S608 - a name of this file


# --- the result file ---


@pytest.mark.os_agnostic
def test_the_file_says_what_it_is(bench: Bench) -> None:
    bench.explain(_changed_file(bench), bench.log([write(A)]))

    with closing(sqlite3.connect(bench.output)) as connection:
        numbers = [connection.execute(f"PRAGMA {name}").fetchone()[0] for name in ("application_id", "user_version")]
        tables = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall()
        indexes = connection.execute("SELECT name FROM sqlite_master WHERE name LIKE 'causes_%'").fetchall()
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert numbers == [PROCMON_APPLICATION_ID, PROCMON_SCHEMA_VERSION] == [0x53445031, 1]
    assert [name for (name,) in tables] == ["causes", "changes", "meta", "processes", "roots"]
    assert {name for (name,) in indexes} == {"causes_change", "causes_process"}


@pytest.mark.os_agnostic
def test_every_column_holds_what_the_log_and_the_diff_say(bench: Bench) -> None:
    old = Side(files=[entry("a.txt", atime_ns=1)], registry={f"HKU\\{USER}": [key(1, "App"), value(1, "v")]})
    new = Side(files=[entry("a.txt", atime_ns=2)], registry={f"HKU\\{USER}": [key(1, "App"), value(1, "v", b"2")]})
    first = event("RegSetValue", "HKCU\\App\\v")
    later = replace(first, filetime=NEW_YEAR + 1000 * SECOND + 1234567)
    log = bench.log([first, later])

    bench.explain(bench.diff(old, new), log)

    hive = f"HKU\\{USER}"
    assert _rows(bench.output, "roots") == [(hive, 1), ("work", 1)]
    assert _rows(bench.output, "processes") == [
        (1, APP.name, APP.pid, APP.parent_pid, APP.image_path, APP.user, APP.command_line, APP.started)
    ]
    # change_id, root, path, value_name, category, noise, volatile, explained
    assert sorted(row[1:] for row in _rows(bench.output, "changes")) == [
        (hive, f"{hive}\\App", "v", "silent", 0, 0, "yes"),
        ("work", A, None, "metadata", 1, 0, "no"),
    ]
    ((number, change_id, *cause),) = _rows(bench.output, "causes")
    times = ("2026-01-01T00:15:00.0000000Z", "2026-01-01T00:16:40.1234567Z")
    assert cause == [1, "RegSetValue", "write", 2, *times, 0, None]
    assert number == 1
    assert change_id in {row[0] for row in _rows(bench.output, "changes") if row[3] == "v"}


@pytest.mark.os_agnostic
def test_the_file_says_what_it_was_made_from(bench: Bench) -> None:
    diff, log = _changed_file(bench), bench.log([write(A)], host="PC-TWO")

    meta = bench.explain(diff, log).meta

    created = meta["created_utc"]
    assert (len(created), created[-1]) == (27, "Z")
    assert {name: meta[name] for name in ("format", "schema_version", "tool_version", "diff")} == {
        "format": "sdproc",
        "schema_version": "1",
        "tool_version": "1.2.3",
        "diff": str(diff),
    }
    assert json.loads(meta["logs"]) == [str(log)]
    assert json.loads(meta["events"]) == {
        "read": 1,
        "changing": 1,
        "outside_time": 0,
        "outside_roots": 0,
        "without_user": 0,
        "write_back": 0,
        "damaged": 0,
        "unknown": 0,
    }
    (notice,) = json.loads(meta["notices"])
    assert notice["code"] == "log_other_host"
    assert all(host in notice["message"] for host in ("PC-ONE", "PC-TWO"))


@pytest.mark.os_agnostic
def test_text_that_is_no_valid_unicode_is_kept_readable(bench: Bench) -> None:
    lone = chr(0xD800)
    diff = _changed_file(bench)
    log = write_pml(
        bench.folder / "log.pml",
        processes=[replace(APP, command_line=f"app.exe {lone}")],
        events=[write(A)],
        host="PC-ONE",
    )

    bench.explain(diff, log)

    assert _rows(bench.output, "processes")[0][6] == "app.exe \\ud800"


# --- who may read the files ---


def _while_open(bench: Bench, look: Callable[[Path], object]) -> list[object]:
    """What *look* finds at the partial result, the working file beside it and the finished result."""
    found: list[object] = []
    before = set(bench.folder.iterdir())

    def fill(sink: ProcmonSink) -> ProcmonResult:
        with open_trace(bench.output):
            made = sorted(set(bench.folder.iterdir()) - before)
            assert len(made) == 2
            found.extend(look(path) for path in made)
        del sink
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        write_procmon(bench.request(bench.folder / "d", bench.folder / "l"), fill)
    assert set(bench.folder.iterdir()) == before
    bench.explain(_changed_file(bench), bench.log([write(A)]))
    return [*found, look(bench.output)]


@pytest.mark.os_posix
def test_only_this_user_may_read_the_files(bench: Bench) -> None:
    bench.folder.chmod(0o777)

    assert _while_open(bench, lambda path: stat.S_IMODE(path.stat().st_mode)) == [0o600] * 3


def _rights(path: Path) -> str:
    """The access list of *path* as SDDL, which names accounts the same in every Windows language."""
    done = subprocess.run(  # noqa: S603 - a path this test made
        ["powershell", "-NoProfile", "-Command", f"(Get-Acl -LiteralPath '{path}').Sddl"],  # noqa: S607 - Windows finds it
        capture_output=True,
        check=True,
        encoding="oem",
        errors="replace",
    )
    return done.stdout.strip()


@pytest.mark.os_windows
def test_the_files_do_not_take_the_rights_of_their_folder(bench: Bench) -> None:
    everyone = "*S-1-1-0:(OI)(CI)(R)"
    subprocess.run(  # noqa: S603 - a path this test made
        ["icacls", str(bench.folder), "/grant", everyone],  # noqa: S607 - Windows finds its own tool
        check=True,
        capture_output=True,
    )

    rights = _while_open(bench, _rights)

    assert all("D:P" in str(found) and ";;;WD)" not in str(found) for found in rights), rights


# --- the diff that is read ---


@pytest.mark.os_agnostic
def test_a_diff_says_when_where_and_what(bench: Bench) -> None:
    hive = f"HKU\\{USER}"
    old = Side(files=[entry("SUB/a.txt")], registry={hive: [key(1, "App")]})
    new = Side(files=[entry("sub/a.txt", "b", changed_at=2)], registry={hive: [key(1, "App", last_write=2)]})

    with open_changes(bench.diff(old, new)) as diff:
        rows = {change.path: change for change in diff.changes()}
        assert [change.change_id for change in diff.changes()] == sorted(row.change_id for row in rows.values())
        started = 1_767_225_600 * 10**9
        # The last microsecond the new snapshot names is still inside.
        assert diff.window_ns == (started, started + 3600 * 10**9 + 999)
        assert diff.hosts == ("PC-ONE", "PC-ONE")
        assert [(root.label, root.is_registry, root.new_os_path) for root in diff.roots] == [
            (hive, True, hive),
            ("work", False, "C:\\work"),
        ]
    file, its_key = rows["C:\\work\\sub\\a.txt"], rows[f"{hive}\\App"]
    assert (file.old_path, file.is_registry, file.value_name) == ("C:\\work\\SUB\\a.txt", False, None)
    assert (its_key.old_path, its_key.is_registry, its_key.value_name) == (None, True, None)


@pytest.mark.os_agnostic
def test_a_file_that_is_only_on_one_side_has_one_path(bench: Bench) -> None:
    with open_changes(bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("b.txt")]))) as diff:
        assert {change.old_path for change in diff.changes()} == {None}


@pytest.mark.os_agnostic
def test_only_a_file_of_both_sides_has_an_old_place(bench: Bench) -> None:
    old, new = Side(files=[entry("a.txt"), entry("b.txt")]), Side(files=[entry("b.txt", "b"), entry("c.txt")])

    with open_changes(bench.diff(old, new, old_facts=DiffFacts(os_path="C:\\before"))) as diff:
        found = {change.category.value: change.old_path for change in diff.changes()}

    assert found == {"added": None, "deleted": None, "silent": "C:\\before\\b.txt"}


@pytest.mark.os_agnostic
def test_a_reading_left_half_way_ends_with_the_diff(bench: Bench) -> None:
    with open_changes(bench.diff(Side(), Side(files=[entry("a.txt"), entry("b.txt")]))) as diff:
        reading = diff.changes()
        next(reading)

    assert list(reading) == []


@pytest.mark.os_agnostic
def test_a_diff_without_readable_times_has_no_window(bench: Bench) -> None:
    with open_changes(_changed_file(bench, DiffFacts(started="some day"))) as diff:
        assert diff.window_ns is None


def _damaged(diff: Path, *statements: str) -> Path:
    with closing(sqlite3.connect(diff)) as connection:
        for statement in statements:
            connection.execute(statement)
        connection.commit()
    return diff


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "statement",
    [
        "PRAGMA application_id = 1",
        "DELETE FROM meta WHERE key = 'old_snapshot'",
        "UPDATE meta SET value = '{' WHERE key = 'new_snapshot'",
        "UPDATE meta SET value = '[1]' WHERE key = 'new_snapshot'",
        """UPDATE meta SET value = '{"host": 1}' WHERE key = 'new_snapshot'""",
        "UPDATE changes SET root = 'elsewhere'",
        "UPDATE changes SET category = 'other'",
        "UPDATE changes SET changed = '7'",
        "UPDATE changes SET path = x'00'",
        "UPDATE changes SET noise = 'yes'",
        "UPDATE changes SET old_kind = 'nothing known'",
        "UPDATE roots SET case_insensitive = 'yes'",
    ],
)
def test_a_damaged_diff_is_refused_and_leaves_nothing(bench: Bench, statement: str) -> None:
    diff = _damaged(_changed_file(bench), "PRAGMA foreign_keys = OFF", statement)
    log = bench.log([write(A)])

    with pytest.raises(StoreFormatError) as caught:
        bench.explain(diff, log)

    assert str(diff) in str(caught.value)
    assert sorted(bench.folder.iterdir()) == [diff, log]
    assert not is_open_here(diff)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("table", ["meta", "roots", "changes"])
def test_a_diff_without_a_table_is_refused(bench: Bench, table: str) -> None:
    diff = _damaged(_changed_file(bench), f"DROP TABLE {table}")

    with pytest.raises((StoreFormatError, StoreAccessError)) as caught:
        bench.explain(diff, bench.log([write(A)]))

    assert str(diff) in str(caught.value)


@pytest.mark.os_agnostic
def test_a_diff_of_another_version_is_refused(bench: Bench) -> None:
    diff = _damaged(_changed_file(bench), "PRAGMA user_version = 99")

    with pytest.raises(SchemaVersionError, match="99"):
        bench.explain(diff, bench.log([]))


@pytest.mark.os_agnostic
def test_a_snapshot_is_no_diff(bench: Bench) -> None:
    snapshot = bench.folder / "one.sdsnap"
    create_snapshot(snapshot, force=False).abort()
    snapshot.write_bytes(b"SQLite format 3\0 and nothing else")

    with pytest.raises((StoreFormatError, StoreAccessError)):
        bench.explain(snapshot, bench.log([]))


# --- memory ---

_PROGRAM = """
import sys
from pathlib import Path

from sysdelta.adapters.store import trace
from sysdelta.application.models import ProcmonRequest
from sysdelta.composition import build_testing

# The working store may use 64 MiB of page cache, which a small run does not fill: that would look like growth.
trace._CACHE_SIZE_KIB = 256
folder = Path(sys.argv[1])
request = ProcmonRequest(
    diff=folder / "changes.sddiff", logs=(folder / "log.pml",), output=folder / "result.sdproc", tool_version="0"
)
result = build_testing().explain_changes(request)
sys.exit(0 if result.causes == int(sys.argv[2]) else 3)
"""


def _many_changes(bench: Bench, count: int) -> int:
    """Changed files, each written by two programs, and as many files written elsewhere."""
    names = [f"folder{number % 50:03}/{number:06}{'x' * 80}.txt" for number in range(count)]
    old = [entry(name) for name in sorted(names)]
    bench.diff(Side(files=old), Side(files=[entry(name, "b", changed_at=2) for name in sorted(names)]))
    paths = [f"C:\\{top}\\{name}".replace("/", "\\") for name in names for top in ("work", "other")]
    bench.log(write(path, by=by) for path in paths for by in (0, BY_INDEXER))
    return count * 2


def _many_causes(bench: Bench, count: int) -> int:
    """One changed file that each of many processes wrote."""
    _changed_file(bench)
    processes = [replace(APP, pid=number + 1, command_line=f"app.exe {number} {'x' * 4000}") for number in range(count)]
    events = (write(A, by=number) for number in range(count))
    write_pml(bench.folder / "log.pml", processes=processes, events=events, host="PC-ONE")
    return count


@pytest.mark.os_posix
@pytest.mark.parametrize(("build", "most"), [(_many_changes, 16_000), (_many_causes, 2_000)])
def test_memory_does_not_grow_with_the_events_the_changes_or_the_causes(
    tmp_path: Path, build: Callable[[Bench, int], int], most: int
) -> None:
    peaks: list[int] = []
    for count in (most // 8, most):
        folder = tmp_path / str(count)
        folder.mkdir()
        causes = build(Bench(folder), count)
        code, peak = run_and_measure([sys.executable, "-c", _PROGRAM, str(folder), str(causes)])
        assert code == 0
        peaks.append(peak)

    print(peaks)
    # Held of a process: its number in the log and in the result, and whether it is System.
    assert peaks[1] <= peaks[0] + 12 * 1024 * 1024, peaks
