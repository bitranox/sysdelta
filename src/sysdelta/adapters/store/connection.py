"""The only place that opens SQLite: connection helpers, error mapping and output preparation.

Every connection is opened through a ``file:`` URI built by ``Path.as_uri()``, so a ``?``,
``#`` or ``%`` in a file name cannot change what is opened, and runs with a 256 KiB page cache.
A writer runs without a rollback journal and without syncs: a store is written to a
``.partial`` file and only renamed into place once it is complete, so a crash leaves at most a
partial file that the next run removes.

No ``sqlite3`` exception leaves the store package: :func:`store_error` turns each into a
:class:`~sysdelta.domain.errors.StoreFormatError` (the file is not a database) or a
:class:`~sysdelta.domain.errors.StoreAccessError` (anything else).
"""

from __future__ import annotations

import sqlite3
import stat
import sys
from typing import TYPE_CHECKING, Final

from ...domain.errors import OutputExistsError, StoreAccessError, StoreFormatError, SysdeltaError
from ...domain.paths import safe_text

if TYPE_CHECKING:
    from pathlib import Path

#: Page cache of every connection, in KiB (``PRAGMA cache_size`` takes it negated).
CACHE_SIZE_KIB: Final = 256

#: SQLite's name for "file is not a database"; the code that tells a format error apart.
_NOT_A_DATABASE: Final = "SQLITE_NOTADB"

#: Mode of a written store on POSIX: a snapshot can hold kept file contents.
_PRIVATE_FILE_MODE: Final = 0o600


def store_error(exc: sqlite3.Error, path: Path) -> SysdeltaError:
    """Map a SQLite error on *path* to the store error a caller reports.

    The mapping goes by SQLite's error name, not by exception class: ``OperationalError`` is a
    subclass of ``DatabaseError``, so the class cannot tell the two cases apart.

    Args:
        exc: The error SQLite raised.
        path: The store file the operation was on.

    Returns:
        ``StoreFormatError`` when *exc* says the file is not a database, else
        ``StoreAccessError``; both name *path*. The caller raises it ``from exc``.

    Example:
        >>> from pathlib import PurePath
        >>> error = sqlite3.OperationalError("unable to open database file")
        >>> type(store_error(error, PurePath("x.sdsnap"))).__name__
        'StoreAccessError'
    """
    # An error built outside the sqlite3 module (a test double) carries no error name.
    if getattr(exc, "sqlite_errorname", None) == _NOT_A_DATABASE:
        return StoreFormatError(f"{path}: not a sysdelta store (the file is not a SQLite database)")
    return StoreAccessError(f"{path}: cannot access the store: {exc}")


def bindable(value: object) -> object:
    r"""Return *value* in the form a store binds it: text through ``safe_text``, others unchanged.

    SQLite refuses a string holding a lone surrogate, which the OS hands out for undecodable
    names; ``safe_text`` writes such a surrogate as its escape instead.

    Args:
        value: A value about to be bound to a statement.

    Returns:
        ``safe_text(value)`` for a ``str``, else *value* itself.

    Example:
        >>> bindable("a" + chr(0xDCFF))
        'a\\udcff'
        >>> bindable(7)
        7
    """
    if isinstance(value, str):
        return safe_text(value)
    return value


def _configure(connection: sqlite3.Connection, pragmas: tuple[str, ...], path: Path) -> sqlite3.Connection:
    """Run *pragmas* on a fresh *connection*, closing it and mapping the error when one fails."""
    try:
        for pragma in pragmas:
            connection.execute(pragma)
    except sqlite3.Error as exc:
        connection.close()
        raise store_error(exc, path) from exc
    return connection


def _connect(uri: str, path: Path) -> sqlite3.Connection:
    """Open *uri*, mapping a connect error to the store error for *path*."""
    try:
        return sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        raise store_error(exc, path) from exc


def open_writer(path: Path) -> sqlite3.Connection:
    """Open (creating) the store file at the absolute *path* for writing.

    Args:
        path: Absolute path of the file to write.

    Returns:
        A connection with the small page cache, no rollback journal and no syncs.

    Raises:
        StoreFormatError: *path* exists and is not a database.
        StoreAccessError: The file cannot be created or opened (for example its directory is
            missing).
    """
    connection = _connect(path.as_uri(), path)
    pragmas = (f"PRAGMA cache_size=-{CACHE_SIZE_KIB}", "PRAGMA journal_mode=OFF", "PRAGMA synchronous=OFF")
    return _configure(connection, pragmas, path)


def open_reader(path: Path) -> sqlite3.Connection:
    """Open the store file at the absolute *path* read-only.

    Args:
        path: Absolute path of the file to read.

    Returns:
        A read-only connection with the small page cache.

    Raises:
        StoreFormatError: The file is not a database (``PRAGMA cache_size`` already reads it).
        StoreAccessError: The file cannot be opened or read.
    """
    connection = _connect(path.as_uri() + "?mode=ro", path)
    return _configure(connection, (f"PRAGMA cache_size=-{CACHE_SIZE_KIB}",), path)


def read_identity(connection: sqlite3.Connection, path: Path) -> tuple[int, int]:
    """Return ``(application_id, user_version)`` of the database behind *connection*.

    Args:
        connection: An open connection to *path*.
        path: The file, named in any error.

    Returns:
        The two header values that identify a store and its schema version.

    Raises:
        StoreFormatError: The file is not a database.
        StoreAccessError: The file cannot be read.
    """
    try:
        application_id = connection.execute("PRAGMA application_id").fetchone()[0]
        user_version = connection.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.Error as exc:
        raise store_error(exc, path) from exc
    return int(application_id), int(user_version)


def _existing_mode(output: Path) -> int | None:
    """Return the ``st_mode`` of *output* (following links), or None when nothing is there."""
    try:
        return output.stat().st_mode
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise StoreAccessError(f"{output}: cannot inspect the output path: {exc}") from exc


def prepare_output(output: Path, partial: Path, *, force: bool) -> None:
    """Refuse an unusable *output* and remove a leftover *partial* file, before anything is written.

    The checks run in this order, each before anything is created or replaced: *output* is a
    directory; *output* exists and is not a regular file (a device node, a FIFO, a socket),
    with or without *force*; *output* exists and *force* is not set.

    Args:
        output: Absolute path of the store the caller will put in place on success.
        partial: The file the caller writes first and renames onto *output*.
        force: Whether an existing regular file at *output* may be replaced.

    Raises:
        StoreAccessError: *output* is a directory or not a regular file, or *partial* cannot
            be removed. No ``__cause__`` for the first two: SQLite was not asked.
        OutputExistsError: *output* exists and *force* is not set.
    """
    mode = _existing_mode(output)
    if mode is not None:
        if stat.S_ISDIR(mode):
            raise StoreAccessError(f"{output}: the output path is a directory")
        if not stat.S_ISREG(mode):
            raise StoreAccessError(f"{output}: the output path exists and is not a regular file")
        if not force:
            raise OutputExistsError(f"{output}: the output file exists (use --force to replace it)")
    try:
        partial.unlink(missing_ok=True)
    except OSError as exc:
        raise StoreAccessError(f"{partial}: cannot remove the leftover partial file: {exc}") from exc


def make_private(path: Path) -> None:
    """Restrict *path* to its owner (mode 0600) on POSIX; a no-op on Windows.

    Args:
        path: A store file this process just created.

    Raises:
        StoreAccessError: The mode cannot be changed.
    """
    if sys.platform == "win32":
        return
    try:
        path.chmod(_PRIVATE_FILE_MODE)
    except OSError as exc:
        raise StoreAccessError(f"{path}: cannot restrict the file mode: {exc}") from exc


__all__ = [
    "CACHE_SIZE_KIB",
    "bindable",
    "make_private",
    "open_reader",
    "open_writer",
    "prepare_output",
    "read_identity",
    "store_error",
]
