"""A reader that closes the output pipe early (``sysdelta show FILE | head -1``).

Each test runs ``python -m sysdelta`` in its own process with stdout on a pipe the test closes,
so the failure reaches the real process boundary, the interpreter's own exit flush included.
The argv lists are literals with paths relative to the working directory the step runs in:
ruff's S603 accepts a subprocess argv only when every element is a literal or
``sys.executable``. stderr goes to a file, so waiting for the process never blocks on a pipe.

A gone reader ends the run with the broken-pipe exit code (141) and nothing on stderr beyond the
log lines: no traceback, no ``Error:`` line, no "Exception ignored" from the exit flush, and
never the 120 the interpreter returns when that flush fails.
"""

from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING

import pytest
from isolated_cli import start_isolated
from procmon_bench import Bench, Side, entry, write
from scratch_env import cache_environ, cache_folder
from snapshot_factory import root_info, write_snapshot

from sysdelta.adapters.cli.exit_codes import ExitCode
from sysdelta.domain.enums import EntryKind
from sysdelta.domain.records import FileRecord

if TYPE_CHECKING:
    from pathlib import Path

#: Rows of about 120 bytes each: far more than a pipe buffer holds, so the writer meets the
#: closed pipe while it still has rows to write.
MANY_ROWS = 2000


def _write_store(directory: Path, rows: int) -> None:
    records = [FileRecord(rel_path=".", kind=EntryKind.DIR, mtime_ns=10, atime_ns=10)]
    records += [
        FileRecord(rel_path=f"{'x' * 100}{n:05}.txt", kind=EntryKind.FILE, size=1, mtime_ns=10, atime_ns=10)
        for n in range(rows)
    ]
    write_snapshot(directory / "store.sdsnap", {root_info("data", "/opt/data"): records})


def _start(directory: Path, *, as_json: bool) -> subprocess.Popen[bytes]:
    stderr = (directory / "stderr.txt").open("wb")
    try:
        if as_json:
            return subprocess.Popen(
                [sys.executable, "-m", "sysdelta", "show", "store.sdsnap", "--json"],
                cwd=directory,
                stdout=subprocess.PIPE,
                stderr=stderr,
            )
        return subprocess.Popen(
            [sys.executable, "-m", "sysdelta", "show", "store.sdsnap"],
            cwd=directory,
            stdout=subprocess.PIPE,
            stderr=stderr,
        )
    finally:
        stderr.close()


def _finish(process: subprocess.Popen[bytes], directory: Path) -> tuple[int, str]:
    returncode = process.wait(timeout=120)
    return returncode, (directory / "stderr.txt").read_text(encoding="utf-8", errors="replace")


def _quiet(stderr: str) -> bool:
    """No traceback, no ``Error:`` line and no message from a failed exit flush."""
    return not any(marker in stderr for marker in ("Traceback", "Error:", "Exception ignored", "Broken pipe"))


@pytest.mark.os_agnostic
@pytest.mark.parametrize("as_json", [False, True], ids=["human", "json"])
def test_show_into_a_pipe_closed_after_the_first_line_ends_with_141(tmp_path: Path, as_json: bool) -> None:
    _write_store(tmp_path, MANY_ROWS)
    process = _start(tmp_path, as_json=as_json)
    assert process.stdout is not None
    first = process.stdout.read(64)
    process.stdout.close()

    returncode, stderr = _finish(process, tmp_path)

    assert first != b""
    assert (returncode, _quiet(stderr)) == (ExitCode.BROKEN_PIPE, True), stderr


@pytest.mark.os_agnostic
def test_a_reader_gone_before_the_first_write_ends_with_141(tmp_path: Path) -> None:
    """A small output is still in the buffer when the reader is gone: only the exit flush meets it."""
    _write_store(tmp_path, 1)
    process = _start(tmp_path, as_json=False)
    assert process.stdout is not None
    process.stdout.close()

    returncode, stderr = _finish(process, tmp_path)

    assert (returncode, _quiet(stderr)) == (ExitCode.BROKEN_PIPE, True), stderr


@pytest.mark.os_agnostic
@pytest.mark.parametrize("as_help", [False, True], ids=["info", "help"])
def test_output_left_in_the_buffer_for_a_gone_reader_ends_with_141(tmp_path: Path, as_help: bool) -> None:
    """``info`` and ``--help`` leave their output in the stream buffer: the exit flush meets the gone reader."""
    stderr_file = (tmp_path / "stderr.txt").open("wb")
    try:
        if as_help:
            process = subprocess.Popen(
                [sys.executable, "-m", "sysdelta", "--help"], cwd=tmp_path, stdout=subprocess.PIPE, stderr=stderr_file
            )
        else:
            process = subprocess.Popen(
                [sys.executable, "-m", "sysdelta", "info"], cwd=tmp_path, stdout=subprocess.PIPE, stderr=stderr_file
            )
    finally:
        stderr_file.close()
    assert process.stdout is not None
    process.stdout.close()

    returncode, stderr = _finish(process, tmp_path)

    assert (returncode, _quiet(stderr)) == (ExitCode.BROKEN_PIPE, True), stderr


@pytest.mark.os_agnostic
@pytest.mark.parametrize("options", [[], ["--json"]], ids=["human", "json"])
def test_procmon_for_a_gone_reader_ends_with_141_and_deletes_its_private_file(
    tmp_path: Path, options: list[str]
) -> None:
    bench = Bench(tmp_path)
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b", changed_at=2)]))
    log = bench.log([write("C:\\work\\a.txt")])
    program = tmp_path / "module_child.py"
    program.write_text(
        'import runpy\n\nrunpy.run_module("sysdelta", run_name="__main__", alter_sys=True)\n', encoding="utf-8"
    )
    process = start_isolated(tmp_path, program, "procmon", str(diff), str(log), *options, env=cache_environ(tmp_path))
    assert process.stdout is not None
    process.stdout.close()
    process.stdout = None

    _, stderr = process.communicate(timeout=120)

    assert (process.returncode, _quiet(stderr)) == (ExitCode.BROKEN_PIPE, True), stderr
    assert list(cache_folder(tmp_path).iterdir()) == []
