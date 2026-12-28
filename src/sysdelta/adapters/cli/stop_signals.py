"""What the program does when a signal tells it to stop.

Ctrl-C (SIGINT), SIGTERM, SIGHUP and, on Windows, Ctrl-Break become an exception in the main thread, so
a command's ``finally`` and ``with`` blocks run before the program ends. Python does that for Ctrl-C
only; the others would end it at once and leave a temporary or half-written file behind. Nothing can be
done about SIGKILL and Windows' TerminateProcess.

Contents:
    * :func:`stop_specs` - what each of these signals leads to.
    * :func:`install_stop_handlers` - set the handlers; ``lib_cli_exit_tools`` calls it.
"""

from __future__ import annotations

import dataclasses
import signal
from typing import TYPE_CHECKING, Final, NoReturn

import lib_cli_exit_tools

from .exit_codes import ExitCode

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from types import FrameType


class StoppedBySignal(BaseException):
    """A signal told the program to stop.

    Not an ``Exception`` on purpose: a command that reports every failure it meets
    (``except Exception``) would report the stop as such a failure and go on.
    """


class _Interrupted(StoppedBySignal):
    """Ctrl-C (SIGINT)."""


class _Terminated(StoppedBySignal):
    """SIGTERM."""


class _HungUp(StoppedBySignal):
    """SIGHUP: the terminal was closed or the connection to it was lost."""


class _Broken(StoppedBySignal):
    """Ctrl-Break on Windows (SIGBREAK)."""


_STOPS: Final[dict[type[BaseException], type[StoppedBySignal]]] = {
    lib_cli_exit_tools.SigIntInterrupt: _Interrupted,
    lib_cli_exit_tools.SigTermInterrupt: _Terminated,
    lib_cli_exit_tools.SigBreakInterrupt: _Broken,
}


def stop_specs() -> list[lib_cli_exit_tools.SignalSpec]:
    """Return what each signal to stop leads to.

    A signal the caller had ignored is left out and stays ignored: a shell starts ``cmd &`` in a script
    with SIGINT ignored, because Ctrl-C is then meant for the script and not for that command, and
    ``nohup`` starts one with SIGHUP ignored.
    """
    specs = [
        dataclasses.replace(spec, exception=_STOPS.get(spec.exception, spec.exception))
        for spec in lib_cli_exit_tools.default_signal_specs()
    ]
    # Not among the library's defaults, and Windows has no such signal.
    hangup: int | None = getattr(signal, "SIGHUP", None)
    if hangup is not None:
        specs.append(
            lib_cli_exit_tools.SignalSpec(
                signum=hangup, exception=_HungUp, message="Terminated (SIGHUP).", exit_code=ExitCode.SIGNAL_HUP
            )
        )
    return [spec for spec in specs if signal.getsignal(spec.signum) != signal.SIG_IGN]


def install_stop_handlers(specs: Sequence[lib_cli_exit_tools.SignalSpec] | None) -> Callable[[], None]:
    """Let each signal of *specs* raise its exception, and return a function that takes that back.

    After the first signal only Ctrl-C still raises, so that a second one does not break off the
    cleaning up: a closed terminal often sends SIGHUP twice. A second Ctrl-C does, for a clean-up that
    hangs.

    Args:
        specs: What each signal leads to; None means :func:`stop_specs`.

    Returns:
        A function that sets the handlers that were there before.
    """
    stops = {spec.signum: spec.exception for spec in (stop_specs() if specs is None else specs)}

    def stop(signum: int, _frame: FrameType | None) -> NoReturn:
        for each in stops:
            if each != signal.SIGINT:
                signal.signal(each, signal.SIG_IGN)
        raise stops[signum]

    before = {signum: signal.signal(signum, stop) for signum in stops}

    def restore() -> None:
        for signum, handler in before.items():
            signal.signal(signum, handler)

    return restore


__all__ = ["StoppedBySignal", "install_stop_handlers", "stop_specs"]
