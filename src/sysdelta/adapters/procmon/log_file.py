"""An open log file: the opening, reading and refusing that the readers of every format share."""

from __future__ import annotations

import os
import stat
from typing import TYPE_CHECKING, BinaryIO

from ...domain.errors import LogFormatError, StoreAccessError

if TYPE_CHECKING:
    from pathlib import Path


class LogFile:
    """A file read at given offsets; every failure names it.

    Raises:
        StoreAccessError: From every method but ``close``, and when it is made: the file cannot be read, or is not a
            regular file.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            # Asked before it is opened: opening a named pipe waits for a writer.
            if not stat.S_ISREG(path.stat().st_mode):
                msg = f"{path}: the log is not a regular file"
                raise StoreAccessError(msg)
            self._handle: BinaryIO = path.open("rb")
        except OSError as exc:
            raise self._unreadable(exc) from exc
        try:
            self.size = os.fstat(self._handle.fileno()).st_size
        except OSError as exc:
            self.close()
            raise self._unreadable(exc) from exc

    def _unreadable(self, exc: OSError) -> StoreAccessError:
        return StoreAccessError(f"{self.path}: cannot read the log: {exc}")

    def refusal(self, reason: object) -> LogFormatError:
        return LogFormatError(f"{self.path}: {reason}")

    def read_up_to(self, at: int, length: int) -> bytes:
        try:
            self._handle.seek(at)
            return self._handle.read(length)
        except OSError as exc:
            raise self._unreadable(exc) from exc

    def read_line(self, at: int, limit: int) -> bytes:
        """Return the line at *at* with its end, or its first *limit* bytes; nothing at the end of the file."""
        try:
            self._handle.seek(at)
            return self._handle.readline(limit)
        except OSError as exc:
            raise self._unreadable(exc) from exc

    def close(self) -> None:
        self._handle.close()


__all__ = ["LogFile"]
