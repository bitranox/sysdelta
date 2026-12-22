"""CLI entry point and execution wrapper.

Provides the main entry point used by console scripts and ``python -m``
execution, ensuring consistent error handling and traceback restoration.

Contents:
    * :func:`main` - Primary entry point for CLI execution.
"""

from __future__ import annotations

import os
import sys
import threading
from typing import TYPE_CHECKING

import click
import lib_cli_exit_tools
import lib_log_rich.runtime
from lib_cli_exit_tools.application.runner import is_gone_reader_error

from sysdelta import __init__conf__

from . import safe_console
from .constants import TRACEBACK_SUMMARY_LIMIT, TRACEBACK_VERBOSE_LIMIT
from .context import (
    apply_traceback_preferences,
    restore_traceback_state,
    snapshot_traceback_state,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from typing import TextIO

    from sysdelta.composition import AppServices


def _run_cli(argv: Sequence[str] | None, *, services_factory: Callable[[], AppServices]) -> int:
    """Execute the CLI with exception handling.

    Args:
        argv: Optional sequence of CLI arguments. None uses sys.argv.
        services_factory: Factory function that returns AppServices. Passed via ctx.obj.

    Returns:
        Exit code produced by the command.
    """
    from .root import cli  # noqa: PLC0415 - deferred: lazy-loads the command tree so importing main stays cheap

    # Use Click's native invocation with obj parameter since lib_cli_exit_tools.run_cli
    # doesn't support passing obj. We replicate its behavior while adding obj support.
    args = list(argv) if argv is not None else sys.argv[1:]

    try:
        # cli is a rich_click group whose own main() reimplements click's Command.main().
        # Under standalone_mode=False it catches the click.exceptions.Exit that ctx.exit()
        # raises and RETURNS its exit code, and it returns a callback's plain return value the
        # same way, so the exit code arrives here as a return value and never as an Exit.
        # Commands therefore exit through ctx.exit() and never raise a bare SystemExit, which
        # would fall into the catch-all branch below and print as "SystemExit: N".
        exit_code = cli.main(
            args=args,
            prog_name=__init__conf__.shell_command,
            obj=services_factory,
            standalone_mode=False,
        )
        return exit_code if isinstance(exit_code, int) else 0
    except click.ClickException as exc:
        exc.show()
        return exc.exit_code
    except BaseException as exc:
        # Catch BaseException (not just Exception) to handle SystemExit, KeyboardInterrupt,
        # and all errors at the CLI boundary. This ensures consistent error formatting via
        # lib_cli_exit_tools regardless of exception type. Intentional, not a bug.
        if _reader_left(exc):
            return _broken_pipe_code()
        tracebacks_enabled = bool(getattr(lib_cli_exit_tools.config, "traceback", False))
        apply_traceback_preferences(tracebacks_enabled)
        length_limit = TRACEBACK_VERBOSE_LIMIT if tracebacks_enabled else TRACEBACK_SUMMARY_LIMIT
        lib_cli_exit_tools.print_exception_message(trace_back=tracebacks_enabled, length_limit=length_limit)
        return lib_cli_exit_tools.get_system_exit_code(exc)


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
        Exit code reported by the CLI run; 141 when the reader of stdout went away before
        everything was written and the run would otherwise have exited 0 (or its own failure
        report was what met the gone reader).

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
    exit_code = 1
    try:
        exit_code = _run_cli(argv, services_factory=services_factory)
    finally:
        if restore_traceback:
            restore_traceback_state(previous_state)
        # Only shutdown logging from main thread to avoid killing logging for other threads.
        is_main_thread = threading.current_thread() is threading.main_thread()
        if is_main_thread and lib_log_rich.runtime.is_initialised():
            _shutdown_logging()
        reader_gone = _flush_standard_streams()
    # A gone reader turns only a success into the broken-pipe code: a command's own failure
    # keeps its code, so a refusal never reads as "the reader left".
    return _broken_pipe_code() if reader_gone and exit_code == 0 else exit_code


def _broken_pipe_code() -> int:
    """The exit code of a run whose output reader went away (141 unless reconfigured)."""
    return int(lib_cli_exit_tools.config.broken_pipe_exit_code)


def _reader_left(exc: BaseException) -> bool:
    """Whether *exc* ended the run because the reader of its output went away.

    click's ``main()`` (rich_click's too) turns an ``EPIPE`` into ``SystemExit(1)`` raised while
    it handles that error, so for a ``SystemExit`` the error it was raised during decides.

    Example:
        >>> import errno
        >>> _reader_left(BrokenPipeError(errno.EPIPE, "Broken pipe"))
        True
        >>> _reader_left(SystemExit(1))
        False
    """
    cause = exc.__context__ if isinstance(exc, SystemExit) else exc
    return isinstance(cause, OSError) and is_gone_reader_error(cause)


def _flush_standard_streams() -> bool:
    """Flush stdout and stderr once more and return whether a reader had gone.

    Output smaller than a stream's buffer reaches the pipe only here. Without this, the
    interpreter's own exit flush meets the closed pipe after every handler has run, prints
    "Exception ignored" and turns the exit code into 120. The original streams are flushed too:
    click replaces ``sys.stdout`` with a wrapper that swallows the error, which leaves the bytes in
    the original stream for the interpreter to fail on.
    """
    streams = (sys.stdout, sys.stderr, sys.__stdout__, sys.__stderr__)
    unique = {id(stream): stream for stream in streams if stream is not None}
    # Every stream is flushed, also after one reported a gone reader: any() would stop there.
    results = [_flush_one(stream) for stream in unique.values()]
    return any(results)


def _flush_one(stream: TextIO) -> bool:
    """Flush *stream*; on a failure discard its bytes and return whether its reader had gone."""
    try:
        stream.flush()
    except OSError as exc:
        _discard_stream(stream)
        return is_gone_reader_error(exc)
    except ValueError:
        # A closed stream has nothing left to flush.
        return False
    return False


def _discard_stream(stream: TextIO) -> None:
    """Point *stream*'s descriptor at the null device, so a later flush of its bytes succeeds."""
    try:
        descriptor = stream.fileno()
        null = os.open(os.devnull, os.O_WRONLY)
    except (OSError, ValueError):
        # A stream with no descriptor (a captured one) has no exit flush to protect.
        return
    try:
        os.dup2(null, descriptor)
    except OSError:
        return
    finally:
        os.close(null)


def _shutdown_logging() -> None:
    """Stop the logging runtime without letting a teardown failure replace the command's result.

    An exception raised in ``main``'s ``finally`` discards the exit code the command
    returned: a slow log sink (an unreachable Graylog) used to end a finished command
    in a ``RuntimeError`` traceback instead. Logging is gone at this point, so the
    warning goes straight to stderr.
    """
    try:
        lib_log_rich.runtime.shutdown()
    except Exception as exc:
        safe_console.echo(f"Warning: logging did not shut down cleanly, some log events may be lost: {exc}", err=True)


__all__ = ["main"]
