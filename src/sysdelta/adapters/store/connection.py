"""The only place that opens SQLite: connection helpers, error mapping and output preparation.

Every connection is opened through a ``file:`` URI built by ``Path.as_uri()``, so a ``?``,
``#`` or ``%`` in a file name cannot change what is opened, and runs with a 256 KiB page cache.
A writer runs without a rollback journal and without syncs: a store is written to a partial
file of its own and only renamed into place once it is complete. :func:`create_partial` makes
that file under a name no other run uses, so two runs writing the same output never touch each
other's file, and whichever renames last leaves its complete store at the output. A crash leaves
its partial file behind; no run removes one, because a partial file of a run that is still
working looks exactly like one that a crash left.

No ``sqlite3`` exception leaves the store package: :func:`store_error` turns each into a
:class:`~sysdelta.domain.errors.StoreFormatError` (the file is not a database) or a
:class:`~sysdelta.domain.errors.StoreAccessError` (anything else).
"""

from __future__ import annotations

import os
import secrets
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

#: Suffix of the file a store or an export is written to before it is renamed into place.
PARTIAL_SUFFIX: Final = ".partial"

#: Mode of a written store or export on POSIX: it can hold kept file contents and the names and
#: ACLs of a whole system.
_PRIVATE_FILE_MODE: Final = 0o600
#: Random bytes in a partial file's name; 64 bits make a clash between two runs negligible.
_PARTIAL_TOKEN_BYTES: Final = 8
#: Names tried before giving up; a clash on every try means something else is creating them.
_PARTIAL_ATTEMPTS: Final = 8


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


def prepare_output(output: Path, *, force: bool) -> None:
    """Refuse an unusable *output* before anything is written.

    The checks run in this order, each before anything is created or replaced: *output* is a
    directory; *output* exists and is not a regular file (a device node, a FIFO, a socket),
    with or without *force*; *output* exists and *force* is not set.

    Args:
        output: Absolute path of the file the caller will put in place on success.
        force: Whether an existing regular file at *output* may be replaced.

    Raises:
        StoreAccessError: *output* is a directory or not a regular file, or cannot be
            inspected. No ``__cause__`` for the first two: SQLite was not asked.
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


def partial_name(output: Path) -> str:
    """Return a new name for a partial file of *output*: ``<name>.<random hex>.partial``.

    Args:
        output: The file the partial file will be renamed onto.

    Returns:
        A file name (no directory) that differs from call to call.

    Example:
        >>> from pathlib import PurePath
        >>> name = partial_name(PurePath("/opt/out.sdsnap"))
        >>> name[:11], name[-8:], len(name)
        ('out.sdsnap.', '.partial', 35)
    """
    return f"{output.name}.{secrets.token_hex(_PARTIAL_TOKEN_BYTES)}{PARTIAL_SUFFIX}"


def _create_exclusive(path: Path) -> None:
    """Create the empty file *path*; fail if anything is already there. Mode 0600 on POSIX."""
    # O_EXCL makes the create fail on any existing entry, a symlink planted there included, so
    # the file this run writes is one no other run or user can have opened first.
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, _PRIVATE_FILE_MODE)
    try:
        if sys.platform != "win32":
            # The umask may have narrowed the mode; pin it so the owner can write the file.
            os.fchmod(descriptor, _PRIVATE_FILE_MODE)
    except OSError:
        os.close(descriptor)
        path.unlink(missing_ok=True)
        raise
    os.close(descriptor)


def create_partial(output: Path) -> Path:
    """Create an empty partial file of *output* in its directory, owned by this run alone.

    The name is :func:`partial_name`; the file is created exclusively (``O_CREAT | O_EXCL``),
    with mode 0600 on POSIX, before any content is written to it, so it is never readable by
    others and never shared with another run. The caller writes it, renames it onto *output*
    and deletes only this file on failure.

    Args:
        output: Absolute path of the file the partial file will be renamed onto.

    Returns:
        The path of the new, empty partial file.

    Raises:
        StoreAccessError: The file cannot be created (its directory is missing, it is not
            writable); the ``OSError`` is the ``__cause__``.
    """
    for _attempt in range(_PARTIAL_ATTEMPTS):
        partial = output.with_name(partial_name(output))
        try:
            _create_exclusive(partial)
        except FileExistsError:
            continue
        except OSError as exc:
            raise StoreAccessError(f"{output}: cannot create the partial file {partial.name}: {exc}") from exc
        return partial
    raise StoreAccessError(f"{output}: cannot create a partial file: every name tried already exists")


__all__ = [
    "CACHE_SIZE_KIB",
    "PARTIAL_SUFFIX",
    "bindable",
    "create_partial",
    "open_reader",
    "open_writer",
    "partial_name",
    "prepare_output",
    "read_identity",
    "store_error",
]
