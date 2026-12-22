"""The content reader: hash, executable type and kept text of one regular file.

A file is opened read-only and read once, in chunks of ``ContentPlan.chunk_bytes`` into a
buffer each thread allocates once and reuses for every file it reads. Its first
:data:`~sysdelta.domain.exetype.EXE_HEAD_BYTES` bytes give the executable type, the chunks feed
the hash, and a file under ``keep_text_under`` is collected so it can be kept as text, whether
or not it is hashed. A file that is neither hashed nor under that limit is read only as far as
its head. The text holds at most the walked size (:meth:`ContentPlan.kept_text_limit`), which is
what the snapshot reserves for it: a read returning more drops the text, it is never cut. Once
the text is dropped and no hash is computed, the read stops, so a file that grows while it is
read is not read to its end for nothing. Memory is one chunk per reading thread plus, for a file
under the limit, at most its walked size (``keep_text_under - 1`` bytes for a record without a
size); nothing else grows with the file size.

A reader made by :class:`ContentReader` asks its ``should_stop`` after every chunk and gives the
read up once it answers True, as :class:`ReadStoppedError`: an interrupted snapshot then waits
for at most one more chunk per worker instead of for every file in flight to be read to its end.
:func:`read_content` never stops.

The file's times are never written: on Linux the open asks for ``O_NOATIME`` and falls back to a
plain open only when the kernel refuses it (the caller does not own the file). The open never
follows a symlink where the OS offers ``O_NOFOLLOW``, and on POSIX it does not block: an entry
swapped for a FIFO or a device after the walker saw a regular file is refused after ``fstat``
as :class:`NotRegularFileError` before a single byte is read.

The content is stored only for the entry the walker described. The file is opened by path after
the walk, so the path may by then name another file (a parent directory swapped for a symlink,
another file moved onto the name), or the file may have been written since. The open
descriptor's ``fstat`` is therefore compared with what the walker read before the read: another
``(st_dev, st_ino)`` is :class:`FileReplacedError`, another size or modification time
:class:`FileChangedError`. After the read the size and modification time are compared with
those before it, so a write during the read is :class:`FileChangedError` too. Either way the row
becomes an error row: its hash would otherwise sit beside the walk's old size and time, and the
next diff would call the file "silent" (content changed, modification time kept).

Example:
    >>> from sysdelta.application.models import ContentPlan, WalkedEntry
    >>> from sysdelta.domain.enums import EntryKind
    >>> from sysdelta.domain.records import FileRecord
    >>> record = FileRecord(rel_path=".", kind=EntryKind.DIR)
    >>> read_content(WalkedEntry(os_path=".", record=record, device=None), plan=ContentPlan()) is record
    True
"""

from __future__ import annotations

import errno
import hashlib
import os
import stat
import sys
import threading
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Protocol

import blake3
import xxhash

from ...domain.enums import EntryKind, HashAlgorithm, HashState
from ...domain.exetype import EXE_HEAD_BYTES, detect_exe_type
from ...domain.records import stored_time_ns

if TYPE_CHECKING:
    from collections.abc import Buffer, Callable

    from ...application.models import ContentPlan, WalkedEntry
    from ...application.ports import MakeReadContent, ReadContent
    from ...domain.records import FileRecord


class NotRegularFileError(OSError):
    """The path no longer names a regular file when it is opened for reading."""


class FileReplacedError(OSError):
    """The path names another file (another device or inode) than the entry the walker described.

    Its content is not the entry's: a parent directory swapped for a symlink would otherwise
    have a file outside the root hashed, and kept as text, under the inside row.
    """


class FileChangedError(OSError):
    """The file's size or modification time is not the walked one, before or after the read.

    It was written after the walker's ``lstat`` or while it was read, so the bytes read do not
    belong to the size and time the row holds.
    """


class ReadStoppedError(OSError):
    """The read was given up because the reader's ``should_stop`` answered True.

    The row carries no hash and no text: the bytes read so far are not the file's content.
    """


class _Hasher(Protocol):
    """The part of a hash object the reader uses."""

    def update(self, data: Buffer, /) -> object: ...

    def hexdigest(self) -> str: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class _Content:
    """What one read of a file produced."""

    head: bytes
    content_hash: str | None
    text: str | None


class _ThreadBuffer(threading.local):
    """One read buffer per thread; it is replaced only when a read asks for another size."""

    buffer: bytearray | None = None


_THREAD_BUFFER = _ThreadBuffer()


def _read_buffer(size: int) -> bytearray:
    """Return this thread's read buffer of ``size`` bytes, allocating it on first use.

    Allocating and zeroing a fresh chunk-sized buffer per file costs more than reading a small
    file, so the buffer is kept for the thread. Only the bytes a read returns are
    ever looked at, so the leftovers of an earlier file in it do no harm.
    """
    buffer = _THREAD_BUFFER.buffer
    if buffer is None or len(buffer) != size:
        buffer = bytearray(size)
        _THREAD_BUFFER.buffer = buffer
    return buffer


def _new_hasher(algorithm: HashAlgorithm) -> _Hasher | None:
    """Return a fresh hash object for ``algorithm``, or None for ``HashAlgorithm.NONE``."""
    match algorithm:
        case HashAlgorithm.SHA256:
            return hashlib.sha256()
        case HashAlgorithm.XXH3:
            return xxhash.xxh3_128()
        case HashAlgorithm.BLAKE3:
            return blake3.blake3()
        case HashAlgorithm.NONE:
            return None


def _open_flags() -> int:
    """Read-only, binary, never following a symlink, never blocking, never touching the atime."""
    flags = os.O_RDONLY
    if sys.platform == "win32":
        flags |= os.O_BINARY
    else:
        flags |= os.O_NOFOLLOW | os.O_NONBLOCK
    if sys.platform == "linux":
        flags |= os.O_NOATIME
    return flags


def _open_regular(path: str) -> tuple[int, os.stat_result]:
    """Open ``path`` for reading; return the descriptor and its ``fstat``, refusing all but a regular file."""
    flags = _open_flags()
    try:
        fd = os.open(path, flags)
    except PermissionError:
        if sys.platform != "linux":
            raise
        # O_NOATIME is allowed only to the file's owner (or CAP_FOWNER); retry without it once.
        fd = os.open(path, flags & ~os.O_NOATIME)
    try:
        result = os.fstat(fd)
    except OSError:
        os.close(fd)
        raise
    if not stat.S_ISREG(result.st_mode):
        os.close(fd)
        raise NotRegularFileError(f"not a regular file: {path!r}")
    return fd, result


def _require_walked(entry: WalkedEntry, result: os.stat_result) -> None:
    """Refuse a descriptor that is not the walked entry, or whose size or mtime moved since the walk.

    The identity is the pair the walk read, ``(st_dev, st_ino)``: inode numbers are unique per
    device only, so a file on another filesystem can carry the walked inode, size and mtime. A
    value the walk did not record (None) is not compared: an entry without a device or a record
    without ``file_id`` makes no claim about that half of the identity, and an mtime outside 64
    bits was recorded as None. The walker sets all four for every regular file.

    Raises:
        FileReplacedError: The device is not the walked one, or the inode is not the record's
            ``file_id``.
        FileChangedError: The size or the modification time is not the record's.
    """
    path, record = entry.os_path, entry.record
    other_device = entry.device is not None and result.st_dev != entry.device
    other_inode = record.file_id is not None and str(result.st_ino) != record.file_id
    if other_device or other_inode:
        raise FileReplacedError(errno.ESTALE, "another file than the walked one is at the path", path)
    size_moved = record.size is not None and result.st_size != record.size
    mtime_moved = record.mtime_ns is not None and stored_time_ns(result.st_mtime_ns) != record.mtime_ns
    if size_moved or mtime_moved:
        raise FileChangedError(errno.ESTALE, "file changed since it was walked", path)


def _require_unchanged_by_read(path: str, fd: int, before: os.stat_result) -> None:
    """Refuse a read during which the file's size or modification time changed.

    Raises:
        FileChangedError: ``fstat`` after the read differs from ``before`` in size or mtime.
    """
    after = os.fstat(fd)
    if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
        raise FileChangedError(errno.ESTALE, "file changed while it was read", path)


def _read_head(fd: int) -> bytes:
    """Read up to :data:`EXE_HEAD_BYTES` bytes from the start of ``fd``."""
    head = b""
    while len(head) < EXE_HEAD_BYTES:
        piece = os.read(fd, EXE_HEAD_BYTES - len(head))
        if not piece:
            break
        head += piece
    return head


def _decode_kept(data: bytearray | None) -> str | None:
    """The kept bytes as text when they are strict UTF-8 without a NUL character, else None."""
    if data is None:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return None if "\0" in text else text


def _keep(kept: bytearray | None, data: memoryview, *, limit: int | None) -> bytearray | None:
    """Append ``data`` to ``kept`` in place while the total stays at most ``limit`` bytes.

    Past the limit the collected bytes are dropped, never cut: a cut text would read as the
    file's content.
    """
    if kept is None or limit is None or len(kept) + len(data) > limit:
        return None
    kept += data
    return kept


def _never_stop() -> bool:
    """The stop check of :func:`read_content`: it reads every file it opens to the end it needs."""
    return False


def _read_all(
    fd: int, *, hasher: _Hasher | None, keep_limit: int | None, chunk_bytes: int, should_stop: Callable[[], bool]
) -> _Content:
    """Read ``fd`` once, feeding the hash and collecting up to ``keep_limit`` bytes of text.

    The read ends at the end of the file, or as soon as the head is complete and neither the
    hash nor the text needs another byte (the text was dropped and nothing is hashed).

    Raises:
        ReadStoppedError: ``should_stop`` answered True after a chunk.
        OSError: The file cannot be read.
    """
    head = bytearray()
    kept = bytearray() if keep_limit is not None else None
    with memoryview(_read_buffer(max(chunk_bytes, EXE_HEAD_BYTES))) as view:
        while count := os.readinto(fd, view):
            if should_stop():
                raise ReadStoppedError(errno.EINTR, "the read was stopped")
            data = view[:count]
            if len(head) < EXE_HEAD_BYTES:
                head += data[: EXE_HEAD_BYTES - len(head)]
            if hasher is not None:
                hasher.update(data)
            kept = _keep(kept, data, limit=keep_limit)
            if hasher is None and kept is None and len(head) >= EXE_HEAD_BYTES:
                break
    content_hash = hasher.hexdigest() if hasher is not None else None
    return _Content(head=bytes(head), content_hash=content_hash, text=_decode_kept(kept))


def _read_file(
    entry: WalkedEntry, *, plan: ContentPlan, hash_state: HashState, should_stop: Callable[[], bool]
) -> _Content:
    """Open and read the walked file as far as ``hash_state`` and the text option need it.

    A file under ``keep_text_under`` is read to its end even when it is not hashed (over
    ``max_hash_size``, or the algorithm is ``none``): its text is kept whatever the hash
    setting, and the walked size bounds what that read holds. Any other unhashed file is read
    only as far as its executable-type head.

    Raises:
        FileReplacedError: The path names another file than the entry's record.
        FileChangedError: The file was written after the walk or during the read.
        ReadStoppedError: ``should_stop`` answered True during the read.
        OSError: The file cannot be opened or read.
    """
    path = entry.os_path
    hasher = _new_hasher(plan.algorithm) if hash_state is HashState.HASHED else None
    keep_limit = plan.kept_text_limit(entry.record.size)
    fd, before = _open_regular(path)
    try:
        _require_walked(entry, before)
        if hasher is None and keep_limit is None:
            content = _Content(head=_read_head(fd), content_hash=None, text=None)
        else:
            content = _read_all(
                fd, hasher=hasher, keep_limit=keep_limit, chunk_bytes=plan.chunk_bytes, should_stop=should_stop
            )
        _require_unchanged_by_read(path, fd, before)
        return content
    finally:
        os.close(fd)


def _planned_state(size: int, plan: ContentPlan) -> HashState:
    """The hash state ``plan`` gives a file of ``size`` bytes, before it is read."""
    if plan.algorithm is HashAlgorithm.NONE:
        return HashState.DISABLED
    if plan.max_hash_size is not None and size > plan.max_hash_size:
        return HashState.SKIPPED_SIZE
    return HashState.HASHED


def read_content(entry: WalkedEntry, *, plan: ContentPlan) -> FileRecord:
    """Return a copy of ``entry.record`` with the content fields of the regular file at ``entry.os_path``.

    Args:
        entry: The entry as the walker yields it: its OS path, its record and its device.
        plan: The hash algorithm, size limits and chunk size.

    Returns:
        The record itself when it is not a regular file or already carries an error. Otherwise
        a copy with ``exe_type``, ``hash_state``, ``content_hash`` and ``text_content`` set;
        when the file cannot be opened or read, ``hash_state`` is ``ERROR``, ``error`` names
        the exception class and no hash or text is set. It never raises ``OSError``. A path
        that names another device than ``entry.device`` or another inode than
        ``record.file_id`` gives the error ``FileReplacedError``; a size or modification time
        other than the record's, at the open or after the read, gives ``FileChangedError``.

    Example:
        >>> from sysdelta.application.models import ContentPlan, WalkedEntry
        >>> from sysdelta.domain.enums import EntryKind
        >>> from sysdelta.domain.records import FileRecord
        >>> gone = FileRecord(rel_path="gone", kind=EntryKind.FILE, size=1)
        >>> entry = WalkedEntry(os_path="no-such-file-for-the-doctest", record=gone, device=None)
        >>> result = read_content(entry, plan=ContentPlan())
        >>> result.hash_state.value, result.error
        ('error', 'FileNotFoundError')
    """
    return _read_record(entry, plan=plan, should_stop=_never_stop)


def _read_record(entry: WalkedEntry, *, plan: ContentPlan, should_stop: Callable[[], bool]) -> FileRecord:
    """:func:`read_content`, asking ``should_stop`` after every chunk it reads."""
    record = entry.record
    if record.kind is not EntryKind.FILE or record.error is not None:
        return record
    size = record.size if record.size is not None else 0
    hash_state = _planned_state(size, plan)
    try:
        content = _read_file(entry, plan=plan, hash_state=hash_state, should_stop=should_stop)
    except OSError as exc:
        return replace(
            record, hash_state=HashState.ERROR, error=type(exc).__name__, content_hash=None, text_content=None
        )
    return replace(
        record,
        exe_type=detect_exe_type(content.head),
        hash_state=hash_state,
        content_hash=content.content_hash,
        text_content=content.text,
    )


class ContentReader:
    """A :class:`~sysdelta.application.ports.ReadContent` that gives up a read once told to stop.

    It reads like :func:`read_content` and asks ``should_stop`` after every chunk. Once that
    answers True the read in progress ends as an error row (:class:`ReadStoppedError`), so a
    stopping run waits for one more chunk per worker, not for every file in flight to be read to
    its end.

    Example:
        >>> from sysdelta.application.models import ContentPlan, WalkedEntry
        >>> from sysdelta.domain.enums import EntryKind
        >>> from sysdelta.domain.records import FileRecord
        >>> reader = ContentReader(should_stop=lambda: True)
        >>> record = FileRecord(rel_path=".", kind=EntryKind.DIR)
        >>> reader(WalkedEntry(os_path=".", record=record, device=None), plan=ContentPlan()) is record
        True
    """

    __slots__ = ("_should_stop",)

    def __init__(self, *, should_stop: Callable[[], bool]) -> None:
        """Make a reader that asks ``should_stop`` after every chunk it reads.

        Args:
            should_stop: Answers True once reads in progress should be given up.
        """
        self._should_stop = should_stop

    def __call__(self, entry: WalkedEntry, *, plan: ContentPlan) -> FileRecord:
        """Return the entry's record with its content fields set, as :func:`read_content` does.

        Args:
            entry: The entry as the walker yields it: its OS path, its record and its device.
            plan: The hash algorithm, size limits and chunk size.

        Returns:
            What :func:`read_content` returns; a read given up because ``should_stop`` answered
            True is an error row with the error ``ReadStoppedError``.
        """
        return _read_record(entry, plan=plan, should_stop=self._should_stop)


if TYPE_CHECKING:
    _assert_read_content: ReadContent = read_content
    _assert_reader: MakeReadContent = ContentReader


__all__ = [
    "ContentReader",
    "FileChangedError",
    "FileReplacedError",
    "NotRegularFileError",
    "ReadStoppedError",
    "read_content",
]
