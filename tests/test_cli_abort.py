"""How the program ends when it is stopped or when nobody reads its output any more.

Each test that sends a signal or closes a pipe runs the program in its own process, so the
failure meets the real process boundary, the interpreter's own exit flush included. ``child.py``
is the console entry point with one replaced service: a deploy that takes long, or one that
reports so many files that they do not fit into a pipe. stderr goes to a file, so waiting for the
process never blocks on a pipe.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING

import pytest

from sysdelta.adapters.cli.exit_codes import ExitCode
from sysdelta.adapters.cli.main import main
from sysdelta.composition import build_testing

if TYPE_CHECKING:
    from pathlib import Path

#: How long a child may take before the test counts it as hung.
PATIENCE_SECONDS = 120

CHILD = """
import dataclasses
import os
import signal
import sys
import time
from pathlib import Path

from sysdelta.adapters.cli.main import main
from sysdelta.composition import build_testing


def slow_deploy(**_):
    try:
        Path("started").touch()
        # In short steps: on Windows only Ctrl-C cuts a sleep short, Ctrl-Break is seen after it.
        for _ in range(6000):
            time.sleep(0.05)
    finally:
        # The test may send a second signal while this runs.
        Path("cleaning").touch()
        for _ in range(int(os.environ.get("CHILD_CLEANS_FOR", "0"))):
            time.sleep(0.05)
        Path("cleaned").touch()


def loud_deploy(**_):
    return [Path("x" * 100 + str(n)) for n in range(3000)]


if "CHILD_IGNORES" in os.environ:
    signal.signal(signal.Signals[os.environ["CHILD_IGNORES"]], signal.SIG_IGN)
deploy = loud_deploy if os.environ.get("CHILD_IS_LOUD") else slow_deploy
sys.exit(main(services_factory=lambda: dataclasses.replace(build_testing(), deploy_configuration=deploy)))
"""


#: ``python -m sysdelta <command>``, with the command taken from the environment.
MODULE_CHILD = """
import os
import runpy
import sys

sys.argv[1:] = [os.environ["CHILD_COMMAND"]]
runpy.run_module("sysdelta", run_name="__main__", alter_sys=True)
"""


#: ``info`` whose logging writes one more line while it stops, as its worker thread does now and then.
LATE_LINE_CHILD = """
import sys

import lib_log_rich.runtime

from sysdelta.adapters.cli.main import main
from sysdelta.composition import build_production

stop_logging = lib_log_rich.runtime.shutdown


def stop_and_write():
    stop_logging()
    sys.stdout.write("a late log line")


lib_log_rich.runtime.shutdown = stop_and_write
sys.exit(main(["info"], services_factory=build_production))
"""


def _start_deploy(directory: Path, *, creationflags: int = 0, **environment: str) -> subprocess.Popen[bytes]:
    (directory / "child.py").write_text(CHILD, encoding="utf-8")
    with (directory / "stderr.txt").open("wb") as stderr:
        return subprocess.Popen(
            [sys.executable, "child.py", "config-deploy", "--target", "user"],
            cwd=directory,
            env={**os.environ, **environment},
            stdout=subprocess.PIPE,
            stderr=stderr,
            creationflags=creationflags,
        )


def _wait_until_started(process: subprocess.Popen[bytes], directory: Path, *, stage: str = "started") -> None:
    deadline = time.monotonic() + PATIENCE_SECONDS
    while not (directory / stage).exists():
        assert process.poll() is None, _stderr(directory)
        assert time.monotonic() < deadline, f"the deploy never came to {stage}"
        time.sleep(0.02)


def _finish(process: subprocess.Popen[bytes], directory: Path) -> tuple[int, str]:
    try:
        returncode = process.wait(timeout=PATIENCE_SECONDS)
    finally:
        process.kill()
        if process.stdout is not None:
            process.stdout.close()
    return returncode, _stderr(directory)


def _stderr(directory: Path) -> str:
    return (directory / "stderr.txt").read_text(encoding="utf-8", errors="replace")


def _quiet(stderr: str) -> bool:
    """No traceback, no ``Error:`` line and no message from a failed exit flush."""
    return not any(marker in stderr for marker in ("Traceback", "Error:", "Exception ignored", "Broken pipe"))


@pytest.mark.os_posix
@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot send these signals to a child process")
@pytest.mark.parametrize(
    ("name", "expected"),
    [("SIGINT", ExitCode.SIGNAL_INT), ("SIGTERM", ExitCode.SIGNAL_TERM), ("SIGHUP", ExitCode.SIGNAL_HUP)],
)
def test_a_signal_stops_the_command_after_its_clean_up(tmp_path: Path, name: str, expected: ExitCode) -> None:
    """The deploy branch catches ``Exception``; the stop must pass it and keep its own exit code."""
    process = _start_deploy(tmp_path)
    _wait_until_started(process, tmp_path)
    process.send_signal(signal.Signals[name])

    returncode, stderr = _finish(process, tmp_path)

    assert (returncode, (tmp_path / "cleaned").exists()) == (expected, True), stderr
    assert "Failed to deploy" not in stderr
    assert _quiet(stderr), stderr


@pytest.mark.os_windows
@pytest.mark.skipif(sys.platform != "win32", reason="Ctrl-Break exists on Windows only")
def test_ctrl_break_stops_the_command_after_its_clean_up(tmp_path: Path) -> None:
    if sys.platform == "win32":
        process = _start_deploy(tmp_path, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        _wait_until_started(process, tmp_path)
        process.send_signal(signal.CTRL_BREAK_EVENT)

        returncode, stderr = _finish(process, tmp_path)

        assert (returncode, (tmp_path / "cleaned").exists()) == (ExitCode.SIGNAL_BREAK, True), stderr


@pytest.mark.os_posix
@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot send these signals to a child process")
@pytest.mark.parametrize("name", ["SIGINT", "SIGHUP"])
def test_a_signal_the_caller_ignores_stays_ignored(tmp_path: Path, name: str) -> None:
    """A shell starts ``cmd &`` in a script with SIGINT ignored, ``nohup`` starts one with SIGHUP ignored."""
    process = _start_deploy(tmp_path, CHILD_IGNORES=name)
    _wait_until_started(process, tmp_path)
    process.send_signal(signal.Signals[name])
    time.sleep(0.3)
    assert process.poll() is None, _stderr(tmp_path)
    process.send_signal(signal.SIGTERM)

    returncode, stderr = _finish(process, tmp_path)

    assert returncode == ExitCode.SIGNAL_TERM, stderr


@pytest.mark.os_posix
@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot send these signals to a child process")
@pytest.mark.parametrize(("second", "cleaned"), [("SIGHUP", True), ("SIGTERM", True), ("SIGINT", False)])
def test_only_ctrl_c_breaks_off_the_clean_up(tmp_path: Path, second: str, cleaned: bool) -> None:
    """A closed terminal often sends SIGHUP twice; Ctrl-C is the way out of a clean-up that hangs."""
    process = _start_deploy(tmp_path, CHILD_CLEANS_FOR="20")
    _wait_until_started(process, tmp_path)
    process.send_signal(signal.Signals["SIGHUP"])
    _wait_until_started(process, tmp_path, stage="cleaning")
    process.send_signal(signal.Signals[second])

    returncode, stderr = _finish(process, tmp_path)

    expected = ExitCode.SIGNAL_HUP if cleaned else ExitCode.SIGNAL_INT
    assert (returncode, (tmp_path / "cleaned").exists()) == (expected, cleaned), stderr


@pytest.mark.os_agnostic
def test_a_reader_that_leaves_after_the_first_lines_ends_the_command_with_141(tmp_path: Path) -> None:
    process = _start_deploy(tmp_path, CHILD_IS_LOUD="1")
    assert process.stdout is not None
    first = process.stdout.read(64)
    process.stdout.close()

    returncode, stderr = _finish(process, tmp_path)

    assert first != b""
    assert (returncode, _quiet(stderr)) == (ExitCode.BROKEN_PIPE, True), stderr


@pytest.mark.os_agnostic
@pytest.mark.parametrize("command", ["info", "--help", "hello"])
def test_a_reader_gone_before_the_first_write_ends_the_command_with_141(tmp_path: Path, command: str) -> None:
    """A small output can still be in the stream buffer: then only the exit flush meets the gone reader."""
    (tmp_path / "module_child.py").write_text(MODULE_CHILD, encoding="utf-8")
    with (tmp_path / "stderr.txt").open("wb") as stderr_file:
        process = subprocess.Popen(
            [sys.executable, "module_child.py"],
            cwd=tmp_path,
            env={**os.environ, "CHILD_COMMAND": command},
            stdout=subprocess.PIPE,
            stderr=stderr_file,
        )
    assert process.stdout is not None
    process.stdout.close()

    returncode, stderr = _finish(process, tmp_path)

    assert (returncode, _quiet(stderr)) == (ExitCode.BROKEN_PIPE, True), stderr


@pytest.mark.os_agnostic
def test_a_log_line_for_a_gone_reader_does_not_change_the_exit_code(tmp_path: Path) -> None:
    """``command 2>&1 | head -1``: the log goes into the same pipe and is written by a thread of its own."""
    (tmp_path / "late_line.py").write_text(LATE_LINE_CHILD, encoding="utf-8")
    reading, writing = os.pipe()
    process = subprocess.Popen([sys.executable, "late_line.py"], cwd=tmp_path, stdout=writing, stderr=writing)
    os.close(writing)
    os.close(reading)
    try:
        assert process.wait(timeout=PATIENCE_SECONDS) == ExitCode.BROKEN_PIPE
    finally:
        process.kill()


@pytest.mark.os_agnostic
def test_main_gives_the_signal_handlers_back(capsys: pytest.CaptureFixture[str]) -> None:
    before = {signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)}

    assert main(["hello"], services_factory=build_testing) == 0

    assert {signum: signal.getsignal(signum) for signum in before} == before
    assert "Hello World" in capsys.readouterr().out


@pytest.mark.os_agnostic
def test_main_runs_outside_the_main_thread(capsys: pytest.CaptureFixture[str]) -> None:
    """Python lets only the main thread set signal handlers; a caller in another thread runs without them."""
    codes: list[int] = []
    worker = threading.Thread(target=lambda: codes.append(main(["hello"], services_factory=build_testing)))
    worker.start()
    worker.join(PATIENCE_SECONDS)

    assert codes == [0]
    assert "Hello World" in capsys.readouterr().out
