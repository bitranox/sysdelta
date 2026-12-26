"""Peak memory of snap, diff, show and export does not grow with the size of the tree or the hive.

Each command runs as its own process, started by the small launcher in ``rss_probe`` so its peak
resident size is its own. A tree of 2,000 files and one of 40,000 are measured; the bound on the
difference is 8 MiB. Measured on a prototype of the store's SQL shapes, the SQL side grows by less
than 1 MiB between such sizes, inside a run-to-run spread of about 0.6 MiB; the rest of the bound is
margin for the walker, the hashing threads and the allocator. Keeping one record per entry would add
38,000 records between the two sizes, well over 20 MiB by estimate, and fail the bound.

The registry is measured with hives of 2,000 and 40,000 keys, two values each: `snap` grew by 5.6 MiB
between them and by 1.5 MiB more up to 160,000 keys. The hive reader marks each place it has listed, one
byte per 32 bytes of the file.

``procmon`` is measured with logs of 30,000 and 300,000 events about the same 5,000 changed files. The
names of a log are kept in a store on disk with a page cache of 64 MiB, so a log of ever new names takes
up to that much more; ``test_store_trace.py`` measures that part. The report is measured apart, on a
result that is written already, because reading a log keeps the number of each program and so grows by a
few hundred bytes for each. Logs with a path of 500 and of 16,000 names show that a path costs no more the deeper it is.
"""

from __future__ import annotations

import dataclasses
import os
import sqlite3
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from hive_builder import HiveBuilder, K, V
from layer_roots import SYSTEM_LAYER_ROOT_VARIABLES, USER_LAYER_ROOT_VARIABLES
from pml_writer import write_csv_log
from procmon_bench import PROCESSES, Bench, Side, delete, entry, rename, write
from procmon_result import Change, write_result, written_by
from rss_probe import run_and_measure
from scratch_env import cache_environ

from sysdelta.domain.procmon import LogProcess

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from pml_writer import EventSpec

SMALL_FILES = 2_000
LARGE_FILES = 40_000
FILES_PER_DIRECTORY = 100
BOUND_BYTES = 8 * 1024 * 1024
#: How far every file's mtime is moved before the second snapshot, so each one becomes a change.
MTIME_SHIFT_NS = 5_000_000_000
CHANGED_FILES = 5_000
SMALL_LOG = 30_000
LARGE_LOG = 300_000


@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class SizeRun:
    """What the commands measured for one tree size."""

    files: int
    snap_rss: int
    diff_rss: int
    diff_rows: int
    show_rss: int
    export_rss: int


def _build_tree(root: Path, files: int) -> None:
    for index in range(files):
        directory = root / f"d{index // FILES_PER_DIRECTORY:04d}"
        if index % FILES_PER_DIRECTORY == 0:
            directory.mkdir(parents=True)
        # 16 bytes, distinct per file.
        (directory / f"f{index:05d}.bin").write_bytes(f"{index:016d}".encode("ascii"))


def _shift_mtimes(root: Path) -> None:
    for directory in root.iterdir():
        for file in directory.iterdir():
            info = file.stat()
            os.utime(file, ns=(info.st_atime_ns, info.st_mtime_ns + MTIME_SHIFT_NS))


def _measured(*args: str) -> int:
    exit_code, rss = run_and_measure([sys.executable, "-m", "sysdelta", *args])
    assert exit_code == 0, args
    return rss


def _count_changes(diff_file: Path) -> int:
    connection = sqlite3.connect(diff_file.as_uri() + "?mode=ro", uri=True)
    try:
        (count,) = connection.execute("SELECT count(*) FROM changes").fetchone()
    finally:
        connection.close()
    return int(count)


def _run_size(base: Path, files: int) -> SizeRun:
    tree = base / "tree"
    _build_tree(tree, files)
    before, after, diff = base / "before.sdsnap", base / "after.sdsnap", base / "out.sddiff"
    snap_rss = _measured("snap", "-o", str(before), "--path", f"t={tree}")
    _shift_mtimes(tree)
    _measured("snap", "-o", str(after), "--path", f"t={tree}")
    diff_rss = _measured("diff", str(before), str(after), "-o", str(diff))
    return SizeRun(
        files=files,
        snap_rss=snap_rss,
        diff_rss=diff_rss,
        diff_rows=_count_changes(diff),
        show_rss=_measured("show", str(diff), "--json"),
        export_rss=_measured("export", str(diff), "--format", "jsonl", "-o", str(base / "out.jsonl")),
    )


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[SizeRun, SizeRun]]:
    """Both tree sizes, snapped twice, diffed, shown and exported, each command measured once.

    Module-scoped, so the function-scoped fixtures that point the configuration layers under
    ``tmp_path`` are not active here: the redirect is set for the commands this fixture starts.
    """
    base = tmp_path_factory.mktemp("memory")
    with pytest.MonkeyPatch.context() as patch:
        for name in (*SYSTEM_LAYER_ROOT_VARIABLES, *USER_LAYER_ROOT_VARIABLES):
            patch.setenv(name, str(base / "config-layers"))
        small = _run_size(base / "small", SMALL_FILES)
        large = _run_size(base / "large", LARGE_FILES)
    yield small, large


@pytest.mark.os_posix
def test_snap_peak_memory_is_flat_across_tree_sizes(runs: tuple[SizeRun, SizeRun]) -> None:
    small, large = runs

    assert large.snap_rss - small.snap_rss <= BOUND_BYTES, (small.snap_rss, large.snap_rss)


@pytest.mark.os_posix
def test_diff_peak_memory_is_flat_across_tree_sizes(runs: tuple[SizeRun, SizeRun]) -> None:
    small, large = runs

    assert large.diff_rows >= LARGE_FILES
    assert large.diff_rss - small.diff_rss <= BOUND_BYTES, (small.diff_rss, large.diff_rss)


@pytest.mark.os_posix
def test_show_and_export_peak_memory_is_flat_across_diff_sizes(runs: tuple[SizeRun, SizeRun]) -> None:
    small, large = runs

    assert large.show_rss - small.show_rss <= BOUND_BYTES, (small.show_rss, large.show_rss)
    assert large.export_rss - small.export_rss <= BOUND_BYTES, (small.export_rss, large.export_rss)


def _write_hive(path: Path, keys: int, *, content: int) -> None:
    """A hive of *keys* keys, a hundred below each key of the first level; *content* changes every one."""
    groups = [
        K(
            f"g{group:04d}",
            subkeys=[
                K(f"k{index:03d}", values=[V("a", b"%032d" % (group * 100 + index + content)), V("b", b"x")])
                for index in range(100)
            ],
        )
        for group in range(keys // 100)
    ]
    path.write_bytes(HiveBuilder().build(K("root", subkeys=groups)).data)


def _registry_run(base: Path, keys: int) -> dict[str, int]:
    """The peak memory of each command on two hives of *keys* keys."""
    base.mkdir()
    before, after, diff = base / "before.sdsnap", base / "after.sdsnap", base / "out.sddiff"
    peaks: list[int] = []
    for content, snapshot in enumerate((before, after)):
        hive = base / f"{content}.hiv"
        _write_hive(hive, keys, content=content)
        peaks.append(_measured("snap", "-o", str(snapshot), "--hive", f"H={hive}"))
    diff_peak = _measured("diff", str(before), str(after), "-o", str(diff))
    assert _count_changes(diff) == keys
    export = ("export", str(diff), "--format", "jsonl", "-o", str(base / "out.jsonl"))
    return {
        "snap": max(peaks),
        "diff": diff_peak,
        "show": _measured("show", str(diff), "--json"),
        "export": _measured(*export),
    }


@pytest.mark.os_posix
def test_registry_peak_memory_is_flat_across_hive_sizes(tmp_path: Path) -> None:
    small = _registry_run(tmp_path / "small", SMALL_FILES)
    large = _registry_run(tmp_path / "large", LARGE_FILES)

    grown = {command: large[command] - peak for command, peak in small.items() if large[command] - peak > BOUND_BYTES}
    assert grown == {}, (small, large)


@pytest.fixture
def cache_in_tmp_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the private file of a ``procmon`` run without ``-o`` out of the user's cache folder."""
    for name, value in cache_environ(tmp_path).items():
        monkeypatch.setenv(name, value)


def _write_log(bench: Bench, kind: str, events: int) -> Path:
    """A log of *events* writes that come round to every changed file again and again."""
    made = (write(f"C:\\work\\f{number % CHANGED_FILES:04}.txt", by=number % 3) for number in range(events))
    return _log_of(bench, kind, made, name=str(events))


def _log_of(bench: Bench, kind: str, made: Iterable[EventSpec], *, name: str) -> Path:
    path = bench.folder / f"{name}.{kind}"
    if kind == "pml":
        return bench.log(made, name=path.name)
    columns = "Time of Day", "Process Name", "PID", "Operation", "Path", "Result", "Detail", "Command Line"
    return write_csv_log(path, processes=PROCESSES, events=made, columns=columns)


@pytest.mark.os_posix
@pytest.mark.usefixtures("cache_in_tmp_path")
@pytest.mark.parametrize(("kind", "options"), [("pml", ()), ("pml", ("--json",)), ("csv", ())])
def test_procmon_peak_memory_is_flat_across_log_sizes(tmp_path: Path, kind: str, options: tuple[str, ...]) -> None:
    bench = Bench(tmp_path)
    names = [f"f{number:04}.txt" for number in range(CHANGED_FILES)]
    diff = bench.diff(
        Side(files=[entry(name) for name in names]), Side(files=[entry(name, "b", changed_at=2) for name in names])
    )

    small, large = (
        _measured("procmon", str(diff), str(_write_log(bench, kind, events)), *options)
        for events in (SMALL_LOG, LARGE_LOG)
    )

    assert large <= small * 1.3, (small, large)


def _deep_events(what: str, names: int) -> list[EventSpec]:
    """Events of one sort about a path of so many names, inside and outside the diff, after a rename.

    Only after a rename does the store look for old names in the paths of the log.
    """
    inside, outside = (f"C:\\{top}" + "\\d" * (names - 2) for top in ("work", "else"))
    first = rename("C:\\work\\x", "C:\\work\\y")
    match what:
        case "write":
            return [first, write(inside), write(outside)]
        case "delete":
            return [first, delete(inside), delete(outside)]
        case "rename from":
            return [first, rename(outside, "C:\\work\\f.txt"), rename(inside, "C:\\work\\f.txt")]
        case _:
            return [first, rename("C:\\work\\f.txt", inside), rename("C:\\work\\g.txt", outside)]


@pytest.mark.os_posix
@pytest.mark.usefixtures("cache_in_tmp_path")
@pytest.mark.parametrize("kind", ["pml", "csv"])
@pytest.mark.parametrize("what", ["write", "delete", "rename from", "rename to"])
def test_procmon_peak_memory_is_flat_across_the_depth_of_a_path(tmp_path: Path, what: str, kind: str) -> None:
    bench = Bench(tmp_path)
    diff = bench.diff(Side(files=[entry("f.txt")]), Side(files=[entry("f.txt", "b", changed_at=2)]))

    # A path in a log of Process Monitor has at most 32,767 characters, so at most 16,383 names.
    small, large = (
        _measured("procmon", str(diff), str(_log_of(bench, kind, _deep_events(what, names), name=str(names))))
        for names in (500, 16_000)
    )

    assert large <= small * 1.3, (small, large)


@pytest.mark.os_posix
@pytest.mark.usefixtures("cache_in_tmp_path")
def test_procmon_peak_memory_is_flat_across_the_depth_of_a_change(tmp_path: Path) -> None:
    peaks: list[int] = []
    for names in (500, 16_000):
        folder = tmp_path / str(names)
        folder.mkdir()
        bench, path = Bench(folder), "d/" * names + "f.txt"
        diff = bench.diff(Side(files=[entry(path)]), Side(files=[entry(path, "b", changed_at=2)]))
        log = bench.log([rename("C:\\work\\x", "C:\\work\\y"), write("C:\\work\\y")])
        peaks.append(_measured("procmon", str(diff), str(log)))

    assert peaks[1] <= peaks[0] * 1.3, peaks


@pytest.mark.os_posix
@pytest.mark.usefixtures("cache_in_tmp_path")
@pytest.mark.parametrize("options", [(), ("--json",)])
def test_the_procmon_report_does_not_collect_the_programs_of_a_change(tmp_path: Path, options: tuple[str, ...]) -> None:
    program = Path(__file__).with_name("procmon_ready_result.py")
    peaks: list[int] = []
    for count in (1_000, 10_000):
        programs = {number: LogProcess(name="app.exe", pid=number) for number in range(1, count + 1)}
        change = Change(number=1, path="C:\\work\\a.txt", acts=[written_by(number) for number in programs])
        result = write_result(tmp_path / f"{count}.sdproc", [change], programs)
        inputs = str(tmp_path / "changes.sddiff"), str(tmp_path / "log.pml")
        exit_code, peak = run_and_measure([sys.executable, str(program), str(result), *inputs, *options])
        assert exit_code == 0
        peaks.append(peak)

    small, large = peaks
    assert large - small <= BOUND_BYTES // 2, (small, large)


@pytest.mark.os_posix
def test_the_probe_measures_the_command_not_the_test_process() -> None:
    held = b"\x01" * (200 * 1024 * 1024)

    exit_code, rss = run_and_measure([sys.executable, "-I", "-c", "pass"])

    assert exit_code == 0
    assert rss < 100 * 1024 * 1024, rss
    assert len(held) == 200 * 1024 * 1024
