"""POSIX-conventional exit codes for CLI error paths.

Provides a single :class:`ExitCode` enum so every ``ctx.exit()`` call in a CLI
command carries a meaningful, grep-friendly integer instead of a bare ``1``.
Commands exit through click's ``Exit`` (what ``ctx.exit()`` raises), never a bare
``SystemExit``; ``adapters/cli/main.py`` turns it into the process exit code.

No command exits with a signal code (129, 130, 141, 143, 149) itself: ``adapters/cli/main.py``
runs the commands through ``lib_cli_exit_tools``, which turns a signal, or a reader that closed
the output pipe, into that code.

Contents:
    * :class:`ExitCode` - IntEnum of all exit codes used by this application.
"""

from __future__ import annotations

from enum import IntEnum


class ExitCode(IntEnum):
    """POSIX-conventional exit codes for CLI error paths.

    Values follow sysexits.h and errno conventions where applicable:

    * 0-1: generic success / failure
    * 2-13: errno-derived codes (ENOENT, EACCES)
    * 22: EINVAL
    * 78: EX_CONFIG (sysexits.h)
    * 110: ETIMEDOUT
    * 128+N: ended by signal N (149 is Ctrl-Break on Windows)

    Example:
        >>> ExitCode.SUCCESS
        <ExitCode.SUCCESS: 0>
        >>> int(ExitCode.CONFIG_ERROR)
        78
    """

    SUCCESS = 0
    GENERAL_ERROR = 1
    FILE_NOT_FOUND = 2
    PERMISSION_DENIED = 13
    INVALID_ARGUMENT = 22
    CONFIG_ERROR = 78
    TIMEOUT = 110
    SIGNAL_HUP = 129
    SIGNAL_INT = 130
    BROKEN_PIPE = 141
    SIGNAL_TERM = 143
    SIGNAL_BREAK = 149


__all__ = ["ExitCode"]
