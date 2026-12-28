"""CLI entry point and execution wrapper.

Provides the main entry point used by console scripts and ``python -m``
execution, ensuring consistent error handling and traceback restoration.

Contents:
    * :func:`main` - Primary entry point for CLI execution.
"""

from __future__ import annotations

import sys
import threading
from typing import TYPE_CHECKING

import lib_cli_exit_tools
import lib_log_rich.runtime

from sysdelta import __init__conf__

from . import safe_console
from .constants import TRACEBACK_SUMMARY_LIMIT, TRACEBACK_VERBOSE_LIMIT
from .context import (
    restore_traceback_state,
    snapshot_traceback_state,
)
from .root import cli
from .stop_signals import install_stop_handlers, stop_specs

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from sysdelta.composition import AppServices


class _CommandWithServices:
    """The command tree as ``lib_cli_exit_tools`` runs it, with the services as click's ``obj``.

    The library's runner has no parameter for ``obj``.
    """

    def __init__(self, services_factory: Callable[[], AppServices]) -> None:
        self._services_factory = services_factory

    def main(
        self,
        args: Sequence[str] | None = None,
        prog_name: str | None = None,
        complete_var: str | None = None,
        standalone_mode: bool = True,
        **extra: object,
    ) -> object:
        """Run the command tree and return click's result: the code of ``ctx.exit()``, or None."""
        try:
            return cli.main(
                args=args,
                prog_name=prog_name,
                complete_var=complete_var,
                standalone_mode=standalone_mode,
                obj=self._services_factory,
                **extra,
            )
        finally:
            # Here and not in main(): the runner flushes the standard streams after this returns, and a
            # log line written later would meet a gone reader in the interpreter's own exit flush.
            _shutdown_logging()


def _run_cli(argv: Sequence[str] | None, *, services_factory: Callable[[], AppServices]) -> int:
    """Execute the CLI with the shared signal, broken-pipe and exception handling.

    Args:
        argv: Optional sequence of CLI arguments. None uses sys.argv.
        services_factory: Factory function that returns AppServices. Passed via ctx.obj.

    Returns:
        Exit code produced by the command.
    """
    with lib_cli_exit_tools.cli_session(
        summary_limit=TRACEBACK_SUMMARY_LIMIT, verbose_limit=TRACEBACK_VERBOSE_LIMIT, restore=False
    ) as run:
        return run(
            _CommandWithServices(services_factory),
            # Never None: click then reads sys.argv itself and expands wildcards in it on Windows.
            argv=list(argv) if argv is not None else sys.argv[1:],
            prog_name=__init__conf__.shell_command,
            signal_specs=stop_specs(),
            signal_installer=install_stop_handlers,
            # Python lets only the main thread set signal handlers.
            install_signals=threading.current_thread() is threading.main_thread(),
        )


def main(
    argv: Sequence[str] | None = None,
    *,
    restore_traceback: bool = True,
    services_factory: Callable[[], AppServices] | None = None,
) -> int:
    """Execute the CLI with error handling and return the exit code.

    Provides the single entry point used by console scripts and
    ``python -m`` execution so that behaviour stays identical across transports.

    Args:
        argv: Optional sequence of CLI arguments. None uses sys.argv.
        restore_traceback: Whether to restore prior traceback configuration after execution.
        services_factory: Factory function returning AppServices. Required.
            Callers outside the adapters layer should pass ``build_production``.

    Returns:
        Exit code reported by the CLI run.

    Raises:
        ValueError: If services_factory is not provided.

    Example:
        >>> from sysdelta.composition import build_production
        >>> exit_code = main(["--help"], services_factory=build_production)  # doctest: +SKIP
        >>> exit_code == 0  # doctest: +SKIP
        True
    """
    if services_factory is None:
        raise ValueError("services_factory is required. Pass build_production from composition layer.")

    previous_state = snapshot_traceback_state()
    try:
        return _run_cli(argv, services_factory=services_factory)
    finally:
        if restore_traceback:
            restore_traceback_state(previous_state)


def _shutdown_logging() -> None:
    """Stop the logging runtime without letting a teardown failure replace the command's result.

    Only the main thread stops it, so that a run in another thread does not end the logging of
    the rest of the program. An exception raised in the caller's ``finally`` would discard the
    exit code the command returned: a slow log sink (an unreachable Graylog) used to end a finished command
    in a ``RuntimeError`` traceback instead. Logging is gone at this point, so the
    warning goes straight to stderr.
    """
    if threading.current_thread() is not threading.main_thread() or not lib_log_rich.runtime.is_initialised():
        return
    try:
        lib_log_rich.runtime.shutdown()
    except Exception as exc:
        safe_console.echo(f"Warning: logging did not shut down cleanly, some log events may be lost: {exc}", err=True)


__all__ = ["main"]
