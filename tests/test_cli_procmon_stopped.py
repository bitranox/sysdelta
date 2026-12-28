"""A ``procmon`` run that is told to stop deletes its private file first.

A child process works on made-up files until it is stopped by a signal its system uses for that. SIGKILL and
Windows' TerminateProcess leave a program no time for anything, so they are not covered.
"""

from __future__ import annotations

import signal
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest
from procmon_bench import Bench, Side, entry, write
from scratch_env import cache_environ, cache_folder
from stopping import PATIENCE, STOPS, hangup, stop, waiting_run

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

_PROGRAM: Final = Path(__file__).with_name("procmon_that_waits.py")


def _waiting_run(bench: Bench, home: Path, stage: str, *options: str) -> AbstractContextManager[subprocess.Popen[str]]:
    """A ``procmon`` run that has come to *stage* and stays there."""
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b", changed_at=2)]))
    log = bench.log([write("C:\\work\\a.txt")] * 3)
    return waiting_run(home, _PROGRAM, stage, str(diff), str(log), *options, env=cache_environ(home))


def _names(folder: Path) -> list[str]:
    return [path.name for path in folder.iterdir()]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("stage", ["reading", "reporting"])
@pytest.mark.parametrize(("name", "code"), STOPS)
def test_a_stopped_run_deletes_its_private_file(tmp_path: Path, stage: str, name: str, code: int) -> None:
    with hangup(signal.SIG_DFL), _waiting_run(Bench(tmp_path), tmp_path, stage) as child:
        before = _names(cache_folder(tmp_path))
        output, errors = stop(child, name)

    assert before
    assert all(each.startswith("procmon-") for each in before)
    assert _names(cache_folder(tmp_path)) == []
    assert (child.returncode, output) == (code, ""), errors
    assert len(errors.splitlines()) == 1, errors


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("name", "code"), STOPS)
def test_a_stopped_run_leaves_no_half_result_for_a_named_file(tmp_path: Path, name: str, code: int) -> None:
    folder = tmp_path / "results"
    folder.mkdir()
    options = ("-o", str(folder / "r.sdproc"))
    with hangup(signal.SIG_DFL), _waiting_run(Bench(tmp_path), tmp_path, "reading", *options) as child:
        before = _names(folder)
        _, errors = stop(child, name)

    assert before
    assert (child.returncode, _names(folder)) == (code, []), errors


@pytest.mark.os_posix
def test_a_hangup_deletes_the_private_file_when_nobody_reads_stderr_any_more(tmp_path: Path) -> None:
    """With the terminal gone, the line about the signal cannot be written."""
    with hangup(signal.SIG_DFL), _waiting_run(Bench(tmp_path), tmp_path, "reading") as child:
        assert child.stderr is not None
        child.stderr.close()
        child.stderr = None
        child.send_signal(signal.Signals["SIGHUP"])
        child.wait(timeout=PATIENCE)

    assert (child.returncode, _names(cache_folder(tmp_path))) == (129, [])


@pytest.mark.os_posix
def test_a_run_started_with_nohup_goes_on_after_a_hangup(tmp_path: Path) -> None:
    """``nohup`` starts a program with SIGHUP ignored; only the SIGTERM after it may stop the run."""
    with hangup(signal.SIG_IGN), _waiting_run(Bench(tmp_path), tmp_path, "reading") as child:
        child.send_signal(signal.Signals["SIGHUP"])
        with pytest.raises(subprocess.TimeoutExpired):
            child.wait(timeout=1)
        _, errors = stop(child, "SIGTERM")

    assert child.returncode == 143, errors
