"""Clean up before the program ends when it is told to stop.

SIGTERM, SIGHUP (the terminal was closed or the connection to it was lost) and, on Windows, Ctrl-Break
end a Python program at once: no ``finally`` and no ``with`` block runs, so a private file would stay
behind. Ctrl-C needs nothing here, Python raises ``KeyboardInterrupt`` for it. Nothing can be done
about SIGKILL and Windows' TerminateProcess.
"""

from __future__ import annotations

import os
import signal
import sys
import threading
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn, TextIO

import click
import lib_cli_exit_tools

from . import safe_console
from .exit_codes import ExitCode

if TYPE_CHECKING:
    from collections.abc import Generator
    from types import FrameType


class _HangupError(lib_cli_exit_tools.CliSignalError):
    """SIGHUP came."""


def _stops() -> dict[int, lib_cli_exit_tools.SignalSpec]:
    """What each signal to stop leads to, SIGHUP only where the system has it and nobody ignores it."""
    stops = {spec.signum: spec for spec in lib_cli_exit_tools.default_signal_specs() if spec.signum != signal.SIGINT}
    hangup: int | None = getattr(signal, "SIGHUP", None)
    # nohup starts a program with SIGHUP ignored, so that it goes on when the terminal is gone.
    if hangup is not None and signal.getsignal(hangup) != signal.SIG_IGN:
        stops[hangup] = lib_cli_exit_tools.SignalSpec(
            signum=hangup, exception=_HangupError, message="Terminated (SIGHUP).", exit_code=ExitCode.SIGNAL_HUP
        )
    return stops


def _give_up_unwritable(stream: TextIO | None) -> None:
    """Send what *stream* still holds to nowhere when nobody takes it.

    Python writes it once more at the very end, and when that fails it ends with code 120 instead.
    """
    if stream is None:
        return
    try:
        stream.flush()
    except OSError:
        with suppress(OSError), Path(os.devnull).open("wb") as nowhere:
            os.dup2(nowhere.fileno(), stream.fileno())


@contextmanager
def clean_stop() -> Generator[None]:
    """Turn a signal to stop into an exception in the block, and end the command with the signal's exit code.

    A second signal is ignored, so that it does not break off the cleaning up. Only the main thread can
    handle signals; in another one the block runs without this.

    Raises:
        click.exceptions.Exit: A signal came; the code is 143 for SIGTERM, 129 for SIGHUP and 149 for
            Ctrl-Break.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    stops = _stops()

    def stop(signum: int, _frame: FrameType | None) -> NoReturn:
        for each in stops:
            signal.signal(each, signal.SIG_IGN)
        raise stops[signum].exception

    before = {signum: signal.signal(signum, stop) for signum in stops}
    try:
        yield
    except lib_cli_exit_tools.CliSignalError as exc:
        spec = next(spec for spec in stops.values() if isinstance(exc, spec.exception))
        # After a hangup there may be no terminal left to write to.
        with suppress(OSError):
            safe_console.echo(spec.message, err=True)
        for stream in (sys.stdout, sys.stderr):
            _give_up_unwritable(stream)
        raise click.exceptions.Exit(spec.exit_code) from exc
    finally:
        for signum, handler in before.items():
            signal.signal(signum, handler)


__all__ = ["clean_stop"]
