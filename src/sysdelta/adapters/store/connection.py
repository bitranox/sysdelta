"""The only place that opens SQLite: connection helpers, error mapping and output preparation.

Every connection is opened through a ``file:`` URI built by ``Path.as_uri()``, so a ``?``,
``#`` or ``%`` in a file name cannot change what is opened, and runs with a 256 KiB page cache.
A UNC path's URI gets an empty authority with the server first in its path
(:func:`sqlite_file_uri`), the one form of it SQLite opens.
A writer runs without a rollback journal and without syncs: a store is written to a partial
file of its own and only renamed into place once it is complete. :func:`create_partial` makes
that file under a name no other run uses, so two runs writing the same output never touch each
other's file. With ``--force`` whichever renames last leaves its complete store at the output;
without it the first one to finish keeps the output and the later one is refused
(:func:`put_in_place`), as is any file that appeared at the output during the run. The partial
file's whole life is kept here for every writer: :func:`write_via_partial` (or, for a writer
spread over several calls, :func:`create_store`, :func:`put_in_place` and
:func:`discard_partial`) removes the run's own partial file on any exception before the content
is complete, ``KeyboardInterrupt`` included, and a failing delete never replaces that exception.
Once the content is complete, a refused or failed rename keeps the partial file and names it in
the error, so the finished work can still be renamed by hand; it is then a leftover like a
crash's, which the next run of the same output reports. :func:`refuse_output_among` refuses
an output that is one of the files the run reads. A crash leaves its partial file behind; no run
removes another's, because a partial file of a run that is still working looks exactly like one
that a crash left; :func:`other_partials` lists them so a caller can say they are there.

No ``sqlite3`` exception leaves the store package: :func:`store_error` turns each into a
:class:`~sysdelta.domain.errors.StoreFormatError` (the file is not a database) or a
:class:`~sysdelta.domain.errors.StoreAccessError` (anything else).
"""

from __future__ import annotations

import contextlib
import os
import secrets
import sqlite3
import stat
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, TypeVar

from ...domain.errors import OutputExistsError, SchemaVersionError, StoreAccessError, StoreFormatError, SysdeltaError
from ...domain.paths import PARTIAL_SUFFIX, PARTIAL_TOKEN_HEX_DIGITS, own_name_key, partial_owner, safe_text
from .private_file import create_private_file

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from pathlib import Path

#: Page cache of every connection, in KiB (``PRAGMA cache_size`` takes it negated).
CACHE_SIZE_KIB: Final = 256

#: SQLite's name for "file is not a database"; the code that tells a format error apart.
_NOT_A_DATABASE: Final = "SQLITE_NOTADB"

#: Start of every URI ``Path.as_uri()`` returns; an authority, if any, follows it.
_FILE_SCHEME: Final = "file://"
#: Start of a ``file:`` URI with an empty authority, the only kind SQLite opens unchanged.
_EMPTY_AUTHORITY: Final = "file:///"

#: Mode of a written store or export on POSIX: it can hold kept file contents and the names and
#: ACLs of a whole system.
_PRIVATE_FILE_MODE: Final = 0o600
#: Random bytes in a partial file's name, two hex digits each, so the name has the exact form
#: :func:`~sysdelta.domain.paths.partial_owner` recognises; 64 bits make a clash between two runs
#: negligible.
_PARTIAL_TOKEN_BYTES: Final = PARTIAL_TOKEN_HEX_DIGITS // 2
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


def fetched_rows(cursor: sqlite3.Cursor, path: Path) -> Iterator[sqlite3.Row]:
    """Yield the rows of *cursor* one at a time, a read error mapped by :func:`store_error`.

    Rows are fetched with ``fetchone`` rather than delegated with ``yield from cursor``: closing a
    generator that delegates to the cursor closes the cursor too, and a generator kept alive by an
    exception's traceback is closed only after its reader closed the connection, where closing
    the cursor raises and Python prints "Exception ignored while closing generator".

    Args:
        cursor: A cursor that has executed a query.
        path: The store file the cursor reads, named in a read error.

    Raises:
        StoreFormatError: The file turned out not to be a SQLite database.
        StoreAccessError: A row could not be read.

    Example:
        >>> connection = sqlite3.connect(":memory:")
        >>> from pathlib import PurePath
        >>> [tuple(row) for row in fetched_rows(connection.execute("SELECT 1, 2"), PurePath("x"))]
        [(1, 2)]
        >>> connection.close()
    """
    while True:
        try:
            row: sqlite3.Row | None = cursor.fetchone()
        except sqlite3.Error as exc:
            raise store_error(exc, path) from exc
        if row is None:
            return
        yield row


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


def sqlite_file_uri(path_uri: str) -> str:
    r"""Return the ``file:`` URI *path_uri* from ``Path.as_uri()`` in the form SQLite opens.

    ``as_uri()`` writes a UNC path ``\\server\share\x`` with the server as the URI
    authority, ``file://server/share/x``. SQLite refuses every authority but an empty one and
    ``localhost``, and it drops ``localhost``, so ``\\localhost\C$\x`` would open ``/C$/x``
    on the current drive. With an empty authority, ``file:////server/share/x``, the path
    ``//server/share/x`` reaches the Windows VFS, which opens it as the UNC path. Only the
    prefix changes: the rest is the text ``as_uri()`` wrote, so its quoting of ``?``, ``#``
    and ``%`` stays intact. A local path, whose URI has an empty authority already, is
    returned unchanged.

    Args:
        path_uri: ``Path.as_uri()`` of an absolute path; it starts with ``file://``.

    Returns:
        *path_uri* with any authority moved into the path behind an empty authority.

    Example:
        >>> sqlite_file_uri("file://server/share/x.sdsnap")
        'file:////server/share/x.sdsnap'
        >>> sqlite_file_uri("file:///opt/x.sdsnap")
        'file:///opt/x.sdsnap'
    """
    if path_uri.startswith(_EMPTY_AUTHORITY):
        return path_uri
    return _EMPTY_AUTHORITY + "/" + path_uri.removeprefix(_FILE_SCHEME)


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
    connection = _connect(sqlite_file_uri(path.as_uri()), path)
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
    connection = _connect(sqlite_file_uri(path.as_uri()) + "?mode=ro", path)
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


def schema_error(path: Path, *, kind: str, found: int, supported: int, redo: str) -> SchemaVersionError:
    """Return the refusal of a store whose schema version is not the one this release reads.

    Args:
        path: The store file.
        kind: What the store is, ``snapshot``, ``diff`` or ``procmon result``.
        found: Its schema version.
        supported: The version this release reads.
        redo: How to make the file again, the way out for an older one. A newer file is not at
            fault, and this release could only make an older one, so there the way out is an upgrade.

    Example:
        >>> from pathlib import Path
        >>> print(schema_error(Path("a.sdsnap"), kind="snapshot", found=9, supported=3, redo="take the snapshot again"))
        a.sdsnap: snapshot schema version 9 is not supported (this release reads version 3); upgrade sysdelta to read it
    """
    advice = "upgrade sysdelta to read it" if found > supported else redo
    return SchemaVersionError(
        f"{path}: {kind} schema version {found} is not supported (this release reads version {supported}); {advice}"
    )


def _existing_mode(output: Path) -> int | None:
    """Return the ``st_mode`` of *output* (following links), or None when nothing is there."""
    try:
        return output.stat().st_mode
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise StoreAccessError(f"{output}: cannot inspect the output path: {exc}") from exc


@dataclass(frozen=True, slots=True, kw_only=True)
class PreparedOutput:
    """An output path that :func:`prepare_output` checked, with the *force* it was checked under.

    The final placement (:func:`put_in_place`, :func:`write_via_partial`) takes this record
    rather than a path and a flag, so it refuses or replaces under the same *force* as the
    check before the work: a writer cannot hand one value to the check and another to the
    rename.

    Attributes:
        path: Absolute path of the file put in place on success.
        force: Whether a file at *path* may be replaced.
    """

    path: Path
    force: bool


def _exists_error(output: Path, *, kept: str = "") -> OutputExistsError:
    """The refusal of an *output* that exists while *force* is not set; *kept* ends the message."""
    return OutputExistsError(f"{output}: the output file exists (use --force to replace it){kept}")


def prepare_output(output: Path, *, force: bool) -> PreparedOutput:
    """Refuse an unusable *output* before anything is written.

    The checks run in this order, each before anything is created or replaced: *output* is a
    directory; *output* exists and is not a regular file (a device node, a FIFO, a socket),
    with or without *force*; *output* exists, a symbolic link whose target is missing
    included, and *force* is not set. The last check counts a dangling link because the
    final placement without *force* refuses any name that is taken, so the refusal comes
    here, before the work, rather than after it.

    Args:
        output: Absolute path of the file the caller will put in place on success.
        force: Whether an existing regular file at *output* may be replaced.

    Returns:
        The checked output, for the final placement.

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
    if not force and (mode is not None or output.is_symlink()):
        raise _exists_error(output)
    return PreparedOutput(path=output, force=force)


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
    """Create the empty file *path*, readable by this user only; fail if anything is already there."""
    if sys.platform == "win32":
        create_private_file(path)
        return
    # O_EXCL makes the create fail on any existing entry, a symlink planted there included, so
    # the file this run writes is one no other run or user can have opened first.
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, _PRIVATE_FILE_MODE)
    try:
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
    with mode 0600 on POSIX and rights for this user, administrators and the system on Windows,
    before any content is written to it, so it is never readable by others and
    never shared with another run. The caller writes it, renames it onto *output*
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


@dataclass(frozen=True, slots=True)
class _OutputName:
    """The name of an output in the two forms a listed name is compared with it in."""

    name: str
    #: Unicode-composed, case kept (:func:`~sysdelta.domain.paths.own_name_key`).
    exact_key: str
    #: Unicode-composed and case-folded.
    folded_key: str

    @classmethod
    def of(cls, name: str) -> _OutputName:
        """Return the comparison forms of the output name *name*."""
        return cls(
            name=name,
            exact_key=own_name_key(name, case_insensitive=False),
            folded_key=own_name_key(name, case_insensitive=True),
        )

    def partial_spelling(self, listed: str) -> str | None:
        """Return the name under which *listed* would be a partial file of this output, or None.

        A name that is a partial file of the output as it stands is returned unchanged. A name
        that is one only once case is folded (``OUT.sdsnap.<16 hex>.partial`` for the output
        ``out.sdsnap``) gives the output's own spelling with the token and suffix in the lower
        case sysdelta writes them in: the name a run of this output would have created.
        """
        if partial_owner(own_name_key(listed, case_insensitive=False)) == self.exact_key:
            return listed
        folded = own_name_key(listed, case_insensitive=True)
        owner = partial_owner(folded)
        if owner is None or owner != self.folded_key:
            return None
        # The folded tail is ASCII by the partial-name rule (".<16 lowercase hex>.partial").
        return self.name + folded[len(owner) :]


def _is_partial_file(listed: Path, spelled: Path, *, lstat: Callable[[Path], os.stat_result]) -> bool:
    """Tell whether the listed entry *listed* is a partial file under the name *spelled*.

    Only a regular file can be one: sysdelta writes no other kind of entry there. A *listed*
    spelled otherwise than *spelled* is one only when both names find the same file (device and
    inode), which is what a directory that ignores case does; on a directory that compares case
    *spelled* is missing or another file. The directory needs no case rule of its own for this.
    Neither name is followed when it is a symbolic link.
    """
    try:
        listed_status = lstat(listed)
        spelled_status = listed_status if listed == spelled else lstat(spelled)
    except FileNotFoundError:
        # Gone since it was listed, or (for *spelled*) a directory that compares case.
        return False
    same_file = (listed_status.st_dev, listed_status.st_ino) == (spelled_status.st_dev, spelled_status.st_ino)
    return stat.S_ISREG(listed_status.st_mode) and same_file


def other_partials(output: Path, *, own: Path, lstat: Callable[[Path], os.stat_result] = os.lstat) -> Iterator[Path]:
    """Yield the partial files of *output* in its directory, other than the file *own*.

    A partial file of *output* is named ``<output name>.<16 hex>.partial`` (see
    :func:`~sysdelta.domain.paths.partial_owner`); each one is a crashed run's leftover or the
    file of a run that is writing *output* right now, and the two cannot be told apart, so
    nothing here removes one. Names are compared in the form
    :func:`~sysdelta.domain.paths.own_name_key` gives (Unicode-composed), so a file the
    filesystem lists in another Unicode form, this run's own included, is judged as the name it
    was created with. A name that matches only once case is folded is one when the output's
    spelling of it finds the same file, as on a directory that ignores case; the output's
    directory needs no case rule of its own for that. Only a regular file is a partial file:
    sysdelta writes no other kind of entry there, so a directory, a symbolic link, a FIFO, a
    socket or a device with such a name is none. The directory is streamed, one entry at a
    time; only the files found are yielded, nothing is kept.

    Args:
        output: Absolute path of the output.
        own: The partial file of the calling run, which is not reported in any spelling.
        lstat: Reads an entry's status without following a symbolic link; a test passes one
            that answers as a directory that ignores case would.

    Yields:
        The path of each other partial file as the directory lists it, in the order it lists
        them.

    Raises:
        OSError: The directory cannot be listed, or its listing fails part-way, or the status of
            a listed partial name cannot be read for another reason than its absence; the files
            yielded before stay valid.
    """
    output_name = _OutputName.of(output.name)
    own_key = own_name_key(own.name, case_insensitive=False)
    with os.scandir(output.parent) as entries:
        for entry in entries:
            spelling = output_name.partial_spelling(entry.name)
            if spelling is None or own_name_key(spelling, case_insensitive=False) == own_key:
                continue
            listed = output.with_name(entry.name)
            if _is_partial_file(listed, output.with_name(spelling), lstat=lstat):
                yield listed


def create_store(partial: Path, schema: str) -> sqlite3.Connection:
    """Open the empty partial file *partial* for writing and create *schema* in it.

    Args:
        partial: The file :func:`create_partial` made.
        schema: The SQL script that creates the store's tables.

    Returns:
        The writer connection (see :func:`open_writer`).

    Raises:
        StoreFormatError: *partial* is not a database.
        StoreAccessError: The file cannot be opened or the schema cannot be written.
    """
    connection = open_writer(partial)
    try:
        try:
            connection.executescript(schema)
        except sqlite3.Error as exc:
            raise store_error(exc, partial) from exc
    except BaseException:
        connection.close()
        raise
    return connection


def _refuse_taken(output: Path) -> None:
    """Raise ``FileExistsError`` when any directory entry, a dangling link included, is at *output*."""
    try:
        os.lstat(output)
    except FileNotFoundError:
        return
    raise FileExistsError(f"{output}: the name is taken")


def _place_new(partial: Path, output: Path) -> None:
    """Give *partial* the name *output* only while no entry has that name; ``FileExistsError`` if one has.

    Windows: ``Path.rename`` (``os.rename``) does not pass ``MOVEFILE_REPLACE_EXISTING``, so
    the move itself refuses an existing target. POSIX: ``rename`` always replaces and the standard library has
    no ``RENAME_NOREPLACE``, so the file gets its second name by ``link``, which refuses an
    existing one in the same call, and loses the partial name afterwards. A file system
    without hard links (FAT, exFAT, many SMB shares) refuses the ``link``; there the name is
    checked and then renamed onto, and an entry created between the two is replaced. A failing
    delete of the partial name after the ``link`` is ignored: the output is complete and in
    place, and the partial name stays behind like a crash's leftover.
    """
    if sys.platform == "win32":
        partial.rename(output)
        return
    try:
        os.link(partial, output)
    except FileExistsError:
        raise
    except OSError:
        _refuse_taken(output)
        partial.rename(output)
        return
    discard_partial(partial)


def _kept_note(partial: Path, what: str) -> str:
    """The end of a placement error that names the kept *partial*; empty when it is gone.

    A rename that failed because the partial file itself vanished (deleted by someone else)
    keeps nothing, and the error must not send the user to a file that is not there.
    """
    if not os.path.lexists(partial):
        return ""
    return f"; the finished {what} is kept as {safe_text(str(partial))} (rename it yourself, or delete it)"


def _placement_error(output: Path, exc: OSError, *, partial: Path, what: str) -> StoreAccessError:
    """The error of a rename onto *output* that failed with *exc*, naming the kept *partial*."""
    return StoreAccessError(f"{output}: cannot put the {what} in place: {exc}{_kept_note(partial, what)}")


def put_in_place(partial: Path, target: PreparedOutput, *, what: str) -> None:
    """Rename the complete partial file *partial* onto the checked output *target*.

    With ``target.force`` an existing file is replaced. Without it, a file that appeared at the
    output after :func:`prepare_output` checked it (another run's, another program's) is not
    replaced: the placement refuses it in the same call that names the file where the platform
    allows that (see ``_place_new`` for the one remaining window, on a file system without hard
    links).

    From this call on the caller never discards *partial*: it is placed, kept, or removed here.
    A refused or failed rename keeps it, because its content is complete and only the last step
    failed (a Windows rename refused while the old output is open elsewhere, a name taken during
    the run): the error names it so it can be renamed by hand. Any other exception, a
    ``KeyboardInterrupt`` included, stops the run, and the partial file is removed here.

    Args:
        partial: The written partial file.
        target: The output as :func:`prepare_output` checked it.
        what: What the file is (``snapshot``, ``diff``, ``export``), named in the error.

    Raises:
        OutputExistsError: ``target.force`` is not set and an entry is at the output now; the
            message names the kept partial file.
        StoreAccessError: The rename fails; the ``OSError`` is the ``__cause__`` and the message
            names the kept partial file.
    """
    output = target.path
    try:
        if target.force:
            partial.replace(output)
        else:
            _place_new(partial, output)
    except FileExistsError as exc:
        if target.force:
            raise _placement_error(output, exc, partial=partial, what=what) from exc
        raise _exists_error(output, kept=_kept_note(partial, what)) from exc
    except OSError as exc:
        raise _placement_error(output, exc, partial=partial, what=what) from exc
    except BaseException:
        discard_partial(partial)
        raise


def discard_partial(partial: Path) -> None:
    """Delete this run's partial file *partial*, if it is still there.

    It runs while another error propagates, so a failure to delete is ignored: it must never
    replace that error. The file is then left behind like a crash's leftover.

    Args:
        partial: The file :func:`create_partial` made for this run.
    """
    with contextlib.suppress(OSError):
        partial.unlink(missing_ok=True)


_T = TypeVar("_T")


def write_via_partial(target: PreparedOutput, write: Callable[[Path], _T], *, what: str) -> _T:
    """Write the output through a partial file of this run: create it, *write*, rename into place.

    On any exception from *write*, ``KeyboardInterrupt`` included, the partial file is deleted
    (see :func:`discard_partial`) and the exception propagates unchanged. A refused or failed
    rename of the complete file keeps it and names it in the error (see :func:`put_in_place`).

    Args:
        target: The output as :func:`prepare_output` checked it.
        write: Writes the complete content into the empty partial file it is given and returns
            what the caller reports; every handle on the file is closed when it returns.
        what: What the file is, named in the rename error.

    Returns:
        What *write* returned.

    Raises:
        OutputExistsError: ``target.force`` is not set and a file appeared at the output; the
            complete partial file is kept and named.
        StoreAccessError: The partial file cannot be created, or cannot be renamed onto the
            output (then it is kept and named).
    """
    partial = create_partial(target.path)
    try:
        result = write(partial)
    except BaseException:
        discard_partial(partial)
        raise
    put_in_place(partial, target, what=what)
    return result


def refuse_output_among(output: Path, sources: Sequence[Path], *, message: str) -> None:
    """Refuse an *output* that is one of the *sources*: replacing it would destroy what is read.

    Args:
        output: Absolute path of the file about to be written.
        sources: The files the run reads.
        message: The reason named after *output* in the error.

    Raises:
        StoreAccessError: *output* is the same file as a source, or cannot be inspected.
    """
    for source in sources:
        try:
            same = output.samefile(source)
        except FileNotFoundError:
            # Nothing at the output yet: it cannot be the same file as any source.
            return
        except OSError as exc:
            raise StoreAccessError(f"{output}: cannot inspect the output path: {exc}") from exc
        if same:
            raise StoreAccessError(f"{output}: {message}")


__all__ = [
    "CACHE_SIZE_KIB",
    "PARTIAL_SUFFIX",
    "PreparedOutput",
    "bindable",
    "create_partial",
    "create_store",
    "discard_partial",
    "fetched_rows",
    "open_reader",
    "open_writer",
    "other_partials",
    "partial_name",
    "prepare_output",
    "put_in_place",
    "read_identity",
    "refuse_output_among",
    "schema_error",
    "sqlite_file_uri",
    "store_error",
    "write_via_partial",
]
