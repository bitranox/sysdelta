"""A ``procmon`` run that is told to stop deletes its private file first.

A child process works on made-up files until it is stopped by the signal its system uses for that. SIGKILL and
Windows' TerminateProcess leave a program no time for anything, so they are not covered.
"""

from __future__ import annotations

import signal
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Final

import click
import pytest
from isolated_cli import clean_environ
from procmon_bench import Bench, Side, entry, write
from procmon_that_waits import READY
from scratch_env import cache_environ, cache_folder

from sysdelta.adapters.cli.clean_stop import clean_stop

if TYPE_CHECKING:
    from collections.abc import Generator

_PROGRAM: Final = Path(__file__).with_name("procmon_that_waits.py")
#: How long a child may take for a step that takes well under a second.
_PATIENCE: Final = 60


@contextmanager
def _waiting_run(bench: Bench, home: Path, stage: str, *options: str) -> Generator[subprocess.Popen[str]]:
    """A ``procmon`` run that has come to *stage* and stays there."""
    diff = bench.diff(Side(files=[entry("a.txt")]), Side(files=[entry("a.txt", "b", changed_at=2)]))
    log = bench.log([write("C:\\work\\a.txt")] * 3)
    child = subprocess.Popen(  # noqa: S603 - fixed argv: this interpreter running a program of the tests
        [sys.executable, str(_PROGRAM), stage, str(diff), str(log), *options],
        env=clean_environ(home, cache_environ(home)),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
        # Ctrl-Break goes to a whole process group, so the child has its own.
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0,
    )
    try:
        assert child.stdout is not None
        ready = child.stdout.readline().strip()
        if ready != READY:
            pytest.fail(f"the run did not come to {stage}: {ready!r} {child.communicate(timeout=_PATIENCE)}")
        yield child
    finally:
        child.kill()
        child.communicate()


@contextmanager
def _deaf_to_ctrl_break() -> Generator[None]:
    """Keep this process alive should Windows deliver the child's Ctrl-Break to it too."""
    if sys.platform != "win32":
        yield
        return
    before = signal.signal(signal.SIGBREAK, signal.SIG_IGN)
    try:
        yield
    finally:
        signal.signal(signal.SIGBREAK, before)


#: The signal that asks a program of this system to stop, and the exit code it leads to.
_STOP, _CODE = ("CTRL_BREAK_EVENT", 149) if sys.platform == "win32" else ("SIGTERM", 143)


def _stop(child: subprocess.Popen[str]) -> tuple[str, str]:
    """Tell *child* to stop, and give what it still wrote to stdout and stderr."""
    with _deaf_to_ctrl_break():
        child.send_signal(getattr(signal, _STOP))
        return child.communicate(timeout=_PATIENCE)


def _names(folder: Path) -> list[str]:
    return [path.name for path in folder.iterdir()]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("stage", ["reading", "reporting"])
def test_a_stopped_run_deletes_its_private_file(tmp_path: Path, stage: str) -> None:
    with _waiting_run(Bench(tmp_path), tmp_path, stage) as child:
        before = _names(cache_folder(tmp_path))
        output, errors = _stop(child)

    assert before
    assert all(name.startswith("procmon-") for name in before)
    assert _names(cache_folder(tmp_path)) == []
    assert (child.returncode, output) == (_CODE, ""), errors
    assert len(errors.splitlines()) == 1, errors


@pytest.mark.os_agnostic
def test_a_stopped_run_leaves_no_half_result_for_a_named_file(tmp_path: Path) -> None:
    folder = tmp_path / "results"
    folder.mkdir()
    with _waiting_run(Bench(tmp_path), tmp_path, "reading", "-o", str(folder / "r.sdproc")) as child:
        before = _names(folder)
        _, errors = _stop(child)

    assert before
    assert (child.returncode, _names(folder)) == (_CODE, []), errors


@pytest.mark.os_agnostic
def test_a_second_signal_does_not_break_off_the_cleaning_up(capsys: pytest.CaptureFixture[str]) -> None:
    cleaned = False
    before = signal.getsignal(signal.SIGTERM)

    with pytest.raises(click.exceptions.Exit) as stopped, clean_stop():
        try:
            signal.raise_signal(signal.SIGTERM)
        finally:
            signal.raise_signal(signal.SIGTERM)
            cleaned = True

    assert cleaned
    assert stopped.value.exit_code == 143
    assert len(capsys.readouterr().err.splitlines()) == 1
    assert signal.getsignal(signal.SIGTERM) == before


@pytest.mark.os_agnostic
def test_a_thread_that_cannot_handle_signals_runs_the_block() -> None:
    ran: list[bool] = []

    def run() -> None:
        with clean_stop():
            ran.append(True)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()

    assert ran == [True]
