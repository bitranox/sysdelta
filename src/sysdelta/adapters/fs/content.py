"""The content reader: hash, executable type and kept text of one regular file.

A file is opened read-only and read once, in chunks of ``ContentPlan.chunk_bytes`` into a
buffer each thread allocates once and reuses for every file it reads. Its first
:data:`~sysdelta.domain.exetype.EXE_HEAD_BYTES` bytes give the executable type, the chunks feed
the hash, and a file under ``keep_text_under`` is collected so it can be kept as text. Memory is
one chunk per reading thread plus, for such a file, at most ``keep_text_under`` bytes; nothing
else grows with the file size.

The file's times are never written: on Linux the open asks for ``O_NOATIME`` and falls back to a
plain open only when the kernel refuses it (the caller does not own the file). The open never
follows a symlink where the OS offers ``O_NOFOLLOW``, and on POSIX it does not block: an entry
swapped for a FIFO or a device after the walker saw a regular file is refused after ``fstat``
as :class:`NotRegularFileError` before a single byte is read.

Example:
    >>> from sysdelta.application.models import ContentPlan
    >>> from sysdelta.domain.enums import EntryKind
    >>> from sysdelta.domain.records import FileRecord
    >>> record = FileRecord(rel_path=".", kind=EntryKind.DIR)
    >>> read_content(".", record, plan=ContentPlan()) is record
    True
"""

from __future__ import annotations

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

if TYPE_CHECKING:
    from collections.abc import Buffer

    from ...application.models import ContentPlan
    from ...application.ports import ReadContent
    from ...domain.records import FileRecord


class NotRegularFileError(OSError):
    """The path no longer names a regular file when it is opened for reading."""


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


def _open_regular(path: str) -> int:
    """Open ``path`` for reading and return the descriptor; refuse anything but a regular file."""
    flags = _open_flags()
    try:
        fd = os.open(path, flags)
    except PermissionError:
        if sys.platform != "linux":
            raise
        # O_NOATIME is allowed only to the file's owner (or CAP_FOWNER); retry without it once.
        fd = os.open(path, flags & ~os.O_NOATIME)
    try:
        mode = os.fstat(fd).st_mode
    except OSError:
        os.close(fd)
        raise
    if not stat.S_ISREG(mode):
        os.close(fd)
        raise NotRegularFileError(f"not a regular file: {path!r}")
    return fd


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


def _keep(kept: bytearray | None, data: memoryview, *, keep_under: int | None) -> bytearray | None:
    """Append ``data`` to ``kept`` in place while the total stays below ``keep_under`` bytes.

    The file may have grown since the walk measured it: once the total reaches the limit the
    collected bytes are dropped and nothing is kept.
    """
    if kept is None or keep_under is None or len(kept) + len(data) >= keep_under:
        return None
    kept += data
    return kept


def _read_all(fd: int, *, hasher: _Hasher | None, keep_under: int | None, chunk_bytes: int) -> _Content:
    """Read ``fd`` to its end once, feeding the hash and collecting text below ``keep_under`` bytes."""
    head = bytearray()
    kept = bytearray() if keep_under is not None else None
    with memoryview(_read_buffer(max(chunk_bytes, EXE_HEAD_BYTES))) as view:
        while count := os.readinto(fd, view):
            data = view[:count]
            if len(head) < EXE_HEAD_BYTES:
                head += data[: EXE_HEAD_BYTES - len(head)]
            if hasher is not None:
                hasher.update(data)
            kept = _keep(kept, data, keep_under=keep_under)
    content_hash = hasher.hexdigest() if hasher is not None else None
    return _Content(head=bytes(head), content_hash=content_hash, text=_decode_kept(kept))


def _read_file(path: str, *, size: int, plan: ContentPlan, hash_state: HashState) -> _Content:
    """Open and read the file as far as ``hash_state`` and the text option need it."""
    hasher = _new_hasher(plan.algorithm) if hash_state is HashState.HASHED else None
    keep_text = plan.keep_text_under is not None and size < plan.keep_text_under
    keep_under = plan.keep_text_under if keep_text and hash_state is not HashState.SKIPPED_SIZE else None
    fd = _open_regular(path)
    try:
        if hasher is None and keep_under is None:
            return _Content(head=_read_head(fd), content_hash=None, text=None)
        return _read_all(fd, hasher=hasher, keep_under=keep_under, chunk_bytes=plan.chunk_bytes)
    finally:
        os.close(fd)


def _planned_state(size: int, plan: ContentPlan) -> HashState:
    """The hash state ``plan`` gives a file of ``size`` bytes, before it is read."""
    if plan.algorithm is HashAlgorithm.NONE:
        return HashState.DISABLED
    if plan.max_hash_size is not None and size > plan.max_hash_size:
        return HashState.SKIPPED_SIZE
    return HashState.HASHED


def read_content(path: str, record: FileRecord, *, plan: ContentPlan) -> FileRecord:
    """Return a copy of ``record`` with the content fields of the regular file at ``path``.

    Args:
        path: The OS path of the entry, as the walker yields it.
        record: The entry's record from the walker.
        plan: The hash algorithm, size limits and chunk size.

    Returns:
        ``record`` itself when it is not a regular file or already carries an error. Otherwise
        a copy with ``exe_type``, ``hash_state``, ``content_hash`` and ``text_content`` set;
        when the file cannot be opened or read, ``hash_state`` is ``ERROR``, ``error`` names
        the exception class and no hash or text is set. It never raises ``OSError``.

    Example:
        >>> from sysdelta.application.models import ContentPlan
        >>> from sysdelta.domain.enums import EntryKind
        >>> from sysdelta.domain.records import FileRecord
        >>> gone = FileRecord(rel_path="gone", kind=EntryKind.FILE, size=1)
        >>> result = read_content("no-such-file-for-the-doctest", gone, plan=ContentPlan())
        >>> result.hash_state.value, result.error
        ('error', 'FileNotFoundError')
    """
    if record.kind is not EntryKind.FILE or record.error is not None:
        return record
    size = record.size if record.size is not None else 0
    hash_state = _planned_state(size, plan)
    try:
        content = _read_file(path, size=size, plan=plan, hash_state=hash_state)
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


if TYPE_CHECKING:
    _assert_read_content: ReadContent = read_content


__all__ = ["NotRegularFileError", "read_content"]
