"""Start a real run in a process of its own that waits at a named point, and tell it to stop there.

Imported by bare name, like ``isolated_cli``. A run that waits says so with the line :data:`READY` on
stdout. Only signals that a program can handle are sent: SIGKILL and Windows' TerminateProcess leave it no
time for anything.
"""

from __future__ import annotations

import signal
import sys
from contextlib import contextmanager
from typing import TYPE_CHECKING, Final

import pytest
from isolated_cli import start_isolated

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Generator, Mapping
    from pathlib import Path

__all__ = ["PATIENCE", "READY", "STOPS", "hangup", "stop", "waiting_run"]

#: The line a program of the tests prints when it waits.
READY: Final = "waiting"
#: How long a child may take for a step that takes well under a second.
PATIENCE: Final = 60

#: The signals that ask a program of this system to stop, each with the exit code it leads to. SIGINT is
#: missing on Windows, where Ctrl-C cannot be sent to one other process.
STOPS: Final = (
    [("CTRL_BREAK_EVENT", 149)] if sys.platform == "win32" else [("SIGINT", 130), ("SIGTERM", 143), ("SIGHUP", 129)]
)


@contextmanager
def waiting_run(home: Path, program: Path, *args: str, env: Mapping[str, str]) -> Generator[subprocess.Popen[str]]:
    """A run of *program* that has come to its named point and stays there; it is gone after the block."""
    # Buffered as for a user: unbuffered, no text would be left to fail on at the very end.
    child = start_isolated(home, program, *args, env={**env, "PYTHONUNBUFFERED": ""})
    try:
        assert child.stdout is not None
        ready = child.stdout.readline().strip()
        if ready != READY:
            pytest.fail(f"the run did not come to its point: {ready!r} {child.communicate(timeout=PATIENCE)}")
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


def stop(child: subprocess.Popen[str], name: str) -> tuple[str, str]:
    """Tell *child* to stop, and give what it still wrote to stdout and stderr."""
    with _deaf_to_ctrl_break():
        child.send_signal(getattr(signal, name))
        return child.communicate(timeout=PATIENCE)


@contextmanager
def hangup(handler: signal.Handlers) -> Generator[None]:
    """Let a child started in the block begin with *handler* for SIGHUP: it inherits what this process has."""
    if sys.platform == "win32":
        yield
        return
    before = signal.signal(signal.SIGHUP, handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGHUP, before)
