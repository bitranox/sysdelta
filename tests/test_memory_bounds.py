"""Peak memory of snap, diff, show and export does not grow with the size of the tree.

Each command runs as its own process, started by the small launcher in ``rss_probe`` so its peak
resident size is its own. A tree of 2,000 files and one of 40,000 are measured; the bound on the
difference is 8 MiB. Measured on a prototype of the store's SQL shapes, the SQL side grows by less
than 1 MiB between such sizes, inside a run-to-run spread of about 0.6 MiB; the rest of the bound is
margin for the walker, the hashing threads and the allocator. Keeping one record per entry would add
38,000 records between the two sizes, well over 20 MiB by estimate, and fail the bound.
"""

from __future__ import annotations

import dataclasses
import os
import sqlite3
import sys
from typing import TYPE_CHECKING

import pytest
from layer_roots import SYSTEM_LAYER_ROOT_VARIABLES, USER_LAYER_ROOT_VARIABLES
from rss_probe import run_and_measure

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

SMALL_FILES = 2_000
LARGE_FILES = 40_000
FILES_PER_DIRECTORY = 100
BOUND_BYTES = 8 * 1024 * 1024
#: How far every file's mtime is moved before the second snapshot, so each one becomes a change.
MTIME_SHIFT_NS = 5_000_000_000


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


@pytest.mark.os_posix
def test_the_probe_measures_the_command_not_the_test_process() -> None:
    held = b"\x01" * (200 * 1024 * 1024)

    exit_code, rss = run_and_measure([sys.executable, "-I", "-c", "pass"])

    assert exit_code == 0
    assert rss < 100 * 1024 * 1024, rss
    assert len(held) == 200 * 1024 * 1024
