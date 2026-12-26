"""Clean up before the program ends when it is told to stop.

SIGTERM, and Ctrl-Break on Windows, end a Python program at once: no ``finally`` and no ``with``
block runs, so a private file would stay behind. Ctrl-C needs nothing here, Python raises
``KeyboardInterrupt`` for it. Nothing can be done about SIGKILL and Windows' TerminateProcess.
"""

from __future__ import annotations

import signal
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING, NoReturn

import click
import lib_cli_exit_tools

from . import safe_console

if TYPE_CHECKING:
    from collections.abc import Generator
    from types import FrameType


@contextmanager
def clean_stop() -> Generator[None]:
    """Turn a signal to stop into an exception in the block, and end the command with the signal's exit code.

    A second signal is ignored, so that it does not break off the cleaning up. Only the main thread can
    handle signals; in another one the block runs without this.

    Raises:
        click.exceptions.Exit: A signal came; the code is 143 for SIGTERM and 149 for Ctrl-Break.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    stops = {spec.signum: spec for spec in lib_cli_exit_tools.default_signal_specs() if spec.signum != signal.SIGINT}

    def stop(signum: int, _frame: FrameType | None) -> NoReturn:
        for each in stops:
            signal.signal(each, signal.SIG_IGN)
        raise stops[signum].exception

    before = {signum: signal.signal(signum, stop) for signum in stops}
    try:
        yield
    except lib_cli_exit_tools.CliSignalError as exc:
        spec = next(spec for spec in stops.values() if isinstance(exc, spec.exception))
        safe_console.echo(spec.message, err=True)
        raise click.exceptions.Exit(spec.exit_code) from exc
    finally:
        for signum, handler in before.items():
            signal.signal(signum, handler)


__all__ = ["clean_stop"]
