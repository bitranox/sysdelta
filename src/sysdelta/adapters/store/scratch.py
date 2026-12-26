r"""The private file ``procmon`` keeps its result in when the user names none.

The result holds command lines, which can hold passwords. So the file lies in a folder of the user's own that
nobody else can open, never in the temp folder, and is deleted when the run ends, however it ends. A killed run
cannot delete anything, so the next run removes what it finds from more than a day ago.

Contents:
    * :func:`cache_base` - the user's cache folder on a platform.
    * :func:`scratch_output` - the path of a result that is deleted when the block ends.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import stat
import sys
import time
from contextlib import contextmanager, suppress
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, Final

from ...domain.errors import StoreAccessError
from ...domain.paths import PARTIAL_SUFFIX, PARTIAL_TOKEN_HEX_DIGITS
from .private_file import attributes_of, has_trusted_owner, open_folder, restrict_folder

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping

logger = logging.getLogger(__name__)

_FOLDER: Final = "sysdelta"
_PRIVATE: Final = 0o700
_TOKEN_BYTES: Final = 8
#: Another run may be using a younger file.
_LEFT_AFTER_SECONDS: Final = 24 * 60 * 60
_WAY_OUT: Final = "name a file for the result with -o FILE"
_PARTIAL: Final = rf"\.[0-9a-f]{{{PARTIAL_TOKEN_HEX_DIGITS}}}{re.escape(PARTIAL_SUFFIX)}"
_LEFTOVER: Final = re.compile(rf"procmon-[0-9a-f]{{{2 * _TOKEN_BYTES}}}\.sdproc(?:{_PARTIAL})?")


def cache_base(environ: Mapping[str, str], platform: str) -> PurePath:
    """Return the folder in which *platform* keeps the caches of the user of *environ*.

    Args:
        environ: The environment variables.
        platform: A value of ``sys.platform``.

    Raises:
        StoreAccessError: The variable that says where it is, is missing or no absolute path.

    Example:
        >>> str(cache_base({"HOME": "/opt/u"}, "linux"))
        '/opt/u/.cache'
    """
    if platform == "win32":
        return _absolute(PureWindowsPath, environ, "LOCALAPPDATA")
    if platform == "darwin":
        return _absolute(PurePosixPath, environ, "HOME") / "Library" / "Caches"
    # The XDG specification has a relative path ignored.
    named = PurePosixPath(environ.get("XDG_CACHE_HOME", ""))
    return named if named.is_absolute() else _absolute(PurePosixPath, environ, "HOME") / ".cache"


def _absolute(kind: type[PurePath], environ: Mapping[str, str], name: str) -> PurePath:
    path = kind(environ.get(name, ""))
    if not path.is_absolute():
        raise StoreAccessError(f"{name} names no folder, so there is no place for a private file; {_WAY_OUT}")
    return path


def _private_folder(environ: Mapping[str, str]) -> Path:
    """sysdelta's own cache folder, made if it is missing and closed to other users."""
    folder = Path(cache_base(environ, sys.platform)) / _FOLDER
    try:
        folder.parent.mkdir(mode=_PRIVATE, parents=True, exist_ok=True)
        with suppress(FileExistsError):
            # Python gives a folder of this very mode a private access list on Windows too, from its first moment.
            folder.mkdir(mode=_PRIVATE)
        _close_to_others(folder)
    except OSError as exc:
        raise StoreAccessError(f"{folder}: {exc.strerror or exc}; {_WAY_OUT}") from exc
    return folder


def _refuse_other_than_folder(folder: Path, *, is_link: bool, is_folder: bool) -> None:
    """Behind a link lies a folder that is not sysdelta's, whose rights and files are not its to change."""
    if is_link:
        raise StoreAccessError(f"{folder}: is a link, and private files go into a folder only; {_WAY_OUT}")
    if not is_folder:
        raise StoreAccessError(f"{folder}: is not a folder; {_WAY_OUT}")


def _refuse_foreign(folder: Path, *, is_ours: bool) -> None:
    """The owner of a folder can open it to others again at any time."""
    if not is_ours:
        raise StoreAccessError(f"{folder}: belongs to another user; {_WAY_OUT}")


def _close_to_others(folder: Path) -> None:
    """Check the folder and take the rights of others away, both on the open folder.

    So the folder that was checked is the one that is changed, whatever its name leads to by now.
    """
    if sys.platform == "win32":
        with open_folder(folder) as handle:
            kind = attributes_of(handle)
            _refuse_other_than_folder(
                folder,
                is_link=bool(kind & stat.FILE_ATTRIBUTE_REPARSE_POINT),
                is_folder=bool(kind & stat.FILE_ATTRIBUTE_DIRECTORY),
            )
            _refuse_foreign(folder, is_ours=has_trusted_owner(handle))
            restrict_folder(handle)
        return
    mode = folder.lstat().st_mode
    _refuse_other_than_folder(folder, is_link=stat.S_ISLNK(mode), is_folder=stat.S_ISDIR(mode))
    opened = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _refuse_foreign(folder, is_ours=os.fstat(opened).st_uid == os.geteuid())
        os.fchmod(opened, _PRIVATE)
    finally:
        os.close(opened)


def _remove_leftovers(folder: Path, now: float) -> None:
    """Delete what killed runs left; what cannot be judged or deleted stays, without an error."""
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if _LEFTOVER.fullmatch(entry.name) and _is_old_file(entry, now):
                    _delete_quietly(Path(entry.path))
    except OSError as exc:
        logger.info("Old private files were not looked for", extra={"error_type": type(exc).__name__})


def _is_old_file(entry: os.DirEntry[str], now: float) -> bool:
    """Whether *entry* is a file, not a link to one, last written over a day before *now*.

    A time in the future gives a negative age, so a file stays while the clock contradicts it.
    """
    try:
        found = entry.stat(follow_symlinks=False)
    except OSError:
        return False
    return stat.S_ISREG(found.st_mode) and now - found.st_mtime > _LEFT_AFTER_SECONDS


def _delete_quietly(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.info("An old private file could not be removed", extra={"error_type": type(exc).__name__})


def _remove_result(output: Path) -> None:
    """Delete *output* and the partial files written for it.

    Raises:
        StoreAccessError: One of them is still there.
    """
    own = re.compile(re.escape(output.name) + rf"(?:{_PARTIAL})?")
    try:
        with os.scandir(output.parent) as entries:
            left = [Path(entry.path) for entry in entries if own.fullmatch(entry.name)]
        for path in left:
            path.unlink(missing_ok=True)
    except OSError as exc:
        raise StoreAccessError(
            f"{output}: the private result could not be deleted ({exc.strerror or exc}); "
            "it holds command lines, which can hold passwords, so delete it yourself"
        ) from exc


@contextmanager
def scratch_output(
    *, environ: Mapping[str, str] | None = None, now: Callable[[], float] = time.time
) -> Generator[Path]:
    """Give the path of a result file only this user can read, and delete that file when the block ends.

    The file does not exist yet; its writer creates it. Leftovers of killed runs are removed first.

    Args:
        environ: The environment variables that name the cache folder; None takes those of the process.
        now: Tells the time, in seconds since 1970.

    Yields:
        The absolute path of the file.

    Raises:
        StoreAccessError: There is no folder for it that is this user's alone, or the file could not be
            deleted. When the block itself failed, its own exception goes on and that is only logged.
    """
    folder = _private_folder(os.environ if environ is None else environ)
    _remove_leftovers(folder, now())
    output = folder / f"procmon-{secrets.token_hex(_TOKEN_BYTES)}.sdproc"
    try:
        yield output
    except BaseException:
        try:
            _remove_result(output)
        except StoreAccessError as exc:
            logger.warning("%s", exc)
        raise
    _remove_result(output)


__all__ = ["cache_base", "scratch_output"]
