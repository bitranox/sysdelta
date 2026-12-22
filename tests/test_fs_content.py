"""The content reader: hash, executable type and kept text of one regular file."""

from __future__ import annotations

import hashlib
import os
import stat
import sys
import threading
import time
import tracemalloc
from dataclasses import replace
from typing import TYPE_CHECKING

import blake3
import pytest
import xxhash
from fs_walk_helpers import YEAR_2300_NS, YEAR_2400_NS, set_far_future_mtime_ns

from sysdelta.adapters.fs.content import ContentReader, read_content
from sysdelta.application.models import ContentPlan, WalkedEntry
from sysdelta.domain.enums import EntryKind, ExeType, HashAlgorithm, HashState
from sysdelta.domain.records import FileRecord

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_ONE_DAY_NS = 24 * 60 * 60 * 1_000_000_000


def _record_from(name: str, info: os.stat_result) -> FileRecord:
    """A record named *name* as the walker builds it from the ``os.lstat`` result *info*."""
    kind = EntryKind.FILE if stat.S_ISREG(info.st_mode) else EntryKind.OTHER
    return FileRecord(
        rel_path=name,
        kind=kind,
        size=info.st_size,
        mode=info.st_mode,
        file_id=str(info.st_ino),
        mtime_ns=info.st_mtime_ns,
    )


def _walked(path: Path, *, record: FileRecord | None = None) -> WalkedEntry:
    """*path* as the walker yields it now: its record (or *record*) and the device ``os.lstat`` reports."""
    info = os.lstat(path)
    walked = record if record is not None else _record_from(path.name, info)
    return WalkedEntry(os_path=str(path), record=walked, device=info.st_dev)


def _write(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path


def _read(path: Path, plan: ContentPlan | None = None) -> FileRecord:
    return read_content(_walked(path), plan=plan or ContentPlan())


def _varied_bytes(count: int) -> bytes:
    """*count* bytes with no repeating period shorter than the input."""
    out = bytearray()
    counter = 0
    while len(out) < count:
        out += hashlib.sha256(counter.to_bytes(8, "big")).digest()
        counter += 1
    return bytes(out[:count])


@pytest.mark.os_agnostic
def test_sha256_is_the_default_and_matches_hashlib(tmp_path: Path) -> None:
    data = b"hello sysdelta\n"
    record = _read(_write(tmp_path / "a.txt", data))
    assert record.hash_state is HashState.HASHED
    assert record.content_hash == hashlib.sha256(data).hexdigest()


@pytest.mark.os_agnostic
def test_xxh3_is_the_128_bit_hex_digest(tmp_path: Path) -> None:
    data = b"hello sysdelta\n"
    record = _read(_write(tmp_path / "a.txt", data), ContentPlan(algorithm=HashAlgorithm.XXH3))
    assert record.content_hash == xxhash.xxh3_128(data).hexdigest()
    assert len(record.content_hash or "") == 32


@pytest.mark.os_agnostic
def test_blake3_matches_the_library(tmp_path: Path) -> None:
    data = b"hello sysdelta\n"
    record = _read(_write(tmp_path / "a.txt", data), ContentPlan(algorithm=HashAlgorithm.BLAKE3))
    assert record.content_hash == blake3.blake3(data).hexdigest()
    assert len(record.content_hash or "") == 64


@pytest.mark.os_agnostic
def test_an_empty_file_is_hashed(tmp_path: Path) -> None:
    record = _read(_write(tmp_path / "empty", b""))
    assert record.hash_state is HashState.HASHED
    assert record.content_hash == hashlib.sha256(b"").hexdigest()
    assert record.exe_type is None


@pytest.mark.os_agnostic
def test_a_file_larger_than_one_chunk_is_hashed_whole(tmp_path: Path) -> None:
    data = _varied_bytes(10_000)
    record = _read(_write(tmp_path / "big.bin", data), ContentPlan(chunk_bytes=4096))
    assert record.content_hash == hashlib.sha256(data).hexdigest()


@pytest.mark.os_agnostic
def test_hash_none_records_disabled_but_still_reads_the_type(tmp_path: Path) -> None:
    record = _read(_write(tmp_path / "a.exe", b"MZ\x90\x00" + b"\x00" * 60), ContentPlan(algorithm=HashAlgorithm.NONE))
    assert record.hash_state is HashState.DISABLED
    assert record.content_hash is None
    assert record.exe_type is ExeType.PE


@pytest.mark.os_agnostic
def test_a_file_over_the_limit_is_skipped_and_one_at_the_limit_is_hashed(tmp_path: Path) -> None:
    plan = ContentPlan(max_hash_size=10)
    at_limit = _read(_write(tmp_path / "ten", b"#!" + b"x" * 8), plan)
    over = _read(_write(tmp_path / "eleven", b"#!" + b"x" * 9), plan)
    assert at_limit.hash_state is HashState.HASHED
    assert at_limit.content_hash == hashlib.sha256(b"#!" + b"x" * 8).hexdigest()
    assert over.hash_state is HashState.SKIPPED_SIZE
    assert over.content_hash is None
    assert over.exe_type is ExeType.SCRIPT


@pytest.mark.os_agnostic
def test_text_under_the_limit_is_kept_when_the_file_is_too_large_to_hash(tmp_path: Path) -> None:
    """Decision 28: any file under keep_text_under keeps its text, whatever max_hash_size says."""
    text = "caf" + chr(0xE9) + " " + "x" * 45 + "\n"
    data = text.encode("utf-8")
    assert len(data) == 52
    record = _read(_write(tmp_path / "t.txt", data), ContentPlan(max_hash_size=10, keep_text_under=1024))
    assert record.hash_state is HashState.SKIPPED_SIZE
    assert record.content_hash is None
    assert record.text_content == text


@pytest.mark.os_agnostic
def test_a_file_too_large_to_hash_and_not_under_the_text_limit_keeps_no_text(tmp_path: Path) -> None:
    data = b"plain text\n" * 10
    record = _read(_write(tmp_path / "t.txt", data), ContentPlan(max_hash_size=10, keep_text_under=len(data)))
    assert record.hash_state is HashState.SKIPPED_SIZE
    assert record.text_content is None


@pytest.mark.os_agnostic
def test_a_directory_record_is_returned_unchanged(tmp_path: Path) -> None:
    record = FileRecord(rel_path="sub", kind=EntryKind.DIR)
    (tmp_path / "sub").mkdir()
    entry = WalkedEntry(os_path=str(tmp_path / "sub"), record=record, device=None)
    assert read_content(entry, plan=ContentPlan()) is record


@pytest.mark.os_agnostic
def test_text_under_the_limit_is_kept(tmp_path: Path) -> None:
    text = "caf" + chr(0xE9) + " ok\n"
    path = _write(tmp_path / "t.txt", text.encode("utf-8"))
    limit = len(text.encode("utf-8")) + 1
    assert _read(path, ContentPlan(keep_text_under=limit)).text_content == text


@pytest.mark.os_agnostic
def test_text_at_the_limit_is_not_kept(tmp_path: Path) -> None:
    data = b"exactly\n"
    record = _read(_write(tmp_path / "t.txt", data), ContentPlan(keep_text_under=len(data)))
    assert record.text_content is None
    assert record.hash_state is HashState.HASHED


@pytest.mark.os_agnostic
def test_a_file_that_grew_to_the_limit_since_the_walk_is_not_kept(tmp_path: Path) -> None:
    data = b"0123456789"
    path = _write(tmp_path / "grew.txt", data)
    walked = FileRecord(rel_path="grew.txt", kind=EntryKind.FILE, size=3)
    record = read_content(_walked(path, record=walked), plan=ContentPlan(keep_text_under=len(data)))
    assert record.text_content is None
    # Its size is no longer the walked one, so no hash is stored beside the walk's size either.
    assert (record.hash_state, record.error, record.content_hash) == (HashState.ERROR, "FileChangedError", None)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("data", [b"\xff\xfe", b"text with a \x00 byte"], ids=["invalid-utf8", "nul"])
def test_binary_content_is_never_kept(tmp_path: Path, data: bytes) -> None:
    record = _read(_write(tmp_path / "b.bin", data), ContentPlan(keep_text_under=1024))
    assert record.text_content is None
    assert record.content_hash == hashlib.sha256(data).hexdigest()


@pytest.mark.os_agnostic
def test_no_text_is_kept_without_the_option(tmp_path: Path) -> None:
    record = _read(_write(tmp_path / "t.txt", b"plain text\n"))
    assert record.text_content is None
    assert record.hash_state is HashState.HASHED


@pytest.mark.os_posix
def test_an_unreadable_file_becomes_an_error_row(tmp_path: Path) -> None:
    if sys.platform == "win32":  # narrows os.geteuid for the type checker; the marker skips it there
        pytest.skip("Windows has no os.geteuid")
    if os.geteuid() == 0:
        pytest.skip("root reads through mode 000")
    path = _write(tmp_path / "secret", b"data")
    path.chmod(0)
    try:
        record = _read(path)
    finally:
        path.chmod(0o600)
    assert record.hash_state is HashState.ERROR
    assert record.error == "PermissionError"
    assert (record.content_hash, record.text_content) == (None, None)


@pytest.mark.os_agnostic
def test_a_vanished_file_becomes_an_error_row(tmp_path: Path) -> None:
    path = _write(tmp_path / "gone", b"data")
    entry = _walked(path)
    path.unlink()
    result = read_content(entry, plan=ContentPlan(keep_text_under=1024))
    assert result.hash_state is HashState.ERROR
    assert result.error == "FileNotFoundError"
    assert (result.content_hash, result.text_content) == (None, None)


@pytest.mark.os_posix
def test_a_fifo_swapped_in_after_the_walk_returns_promptly_as_an_error(tmp_path: Path) -> None:
    if sys.platform == "win32":  # narrows os.mkfifo for the type checker; the marker skips it there
        pytest.skip("Windows has no os.mkfifo")
    path = _write(tmp_path / "swapped", b"data")
    entry = _walked(path)
    path.unlink()
    os.mkfifo(path)
    started = time.monotonic()
    result = read_content(entry, plan=ContentPlan())
    assert time.monotonic() - started < 5
    assert result.hash_state is HashState.ERROR
    assert result.error == "NotRegularFileError"
    assert result.content_hash is None


@pytest.mark.os_agnostic
def test_a_file_appended_to_since_the_walk_becomes_an_error_row(tmp_path: Path) -> None:
    # Stored as HASHED, the new hash would sit beside the walk's old size and mtime, and the
    # next diff would call the file "silent": content changed, mtime kept.
    path = _write(tmp_path / "app.log", b"first line\n")
    entry = _walked(path)
    with path.open("ab") as log:
        log.write(b"second line\n")
    result = read_content(entry, plan=ContentPlan(keep_text_under=1024))
    assert result.hash_state is HashState.ERROR
    assert result.error == "FileChangedError"
    assert (result.content_hash, result.text_content, result.size) == (None, None, entry.record.size)


@pytest.mark.os_agnostic
def test_a_file_rewritten_with_the_same_size_since_the_walk_becomes_an_error_row(tmp_path: Path) -> None:
    path = _write(tmp_path / "conf.ini", b"mode=old\n")
    os.utime(path, ns=(_ONE_DAY_NS, _ONE_DAY_NS))
    entry = _walked(path)
    path.write_bytes(b"mode=new\n")
    os.utime(path, ns=(2 * _ONE_DAY_NS, 2 * _ONE_DAY_NS))
    result = read_content(entry, plan=ContentPlan())
    assert result.hash_state is HashState.ERROR
    assert result.error == "FileChangedError"
    assert result.content_hash is None


@pytest.mark.os_agnostic
def test_another_file_moved_onto_the_path_becomes_an_error_row(tmp_path: Path) -> None:
    # Same size and same mtime: only the identity tells the two files apart. The first file is
    # kept under another name, so the new one cannot reuse its inode.
    path = _write(tmp_path / "f.txt", b"inside\n")
    os.utime(path, ns=(_ONE_DAY_NS, _ONE_DAY_NS))
    entry = _walked(path)
    path.rename(tmp_path / "kept-aside.txt")
    other = _write(tmp_path / "other.txt", b"outside")
    os.utime(other, ns=(_ONE_DAY_NS, _ONE_DAY_NS))
    other.rename(path)
    result = read_content(entry, plan=ContentPlan(keep_text_under=1024))
    assert result.hash_state is HashState.ERROR
    assert result.error == "FileReplacedError"
    assert (result.content_hash, result.text_content) == (None, None)


@pytest.mark.os_agnostic
def test_a_file_with_the_walked_inode_on_another_device_becomes_an_error_row(tmp_path: Path) -> None:
    # Inode numbers are unique per device only: a file on another filesystem with the walked
    # inode, size and mtime differs from the walked one in its device alone.
    path = _write(tmp_path / "f.txt", b"inside\n")
    walked = _walked(path)
    assert walked.device is not None
    entry = replace(walked, device=walked.device + 1)
    result = read_content(entry, plan=ContentPlan(keep_text_under=1024))
    assert (result.hash_state, result.error) == (HashState.ERROR, "FileReplacedError")
    assert (result.content_hash, result.text_content) == (None, None)


@pytest.mark.os_agnostic
def test_a_walked_entry_without_a_device_is_read_on_its_inode_alone(tmp_path: Path) -> None:
    data = b"inside\n"
    path = _write(tmp_path / "f.txt", data)
    entry = replace(_walked(path), device=None)
    result = read_content(entry, plan=ContentPlan())
    assert (result.hash_state, result.content_hash) == (HashState.HASHED, hashlib.sha256(data).hexdigest())


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("reader", "plan"),
    [("readinto", ContentPlan(chunk_bytes=4096)), ("read", ContentPlan(algorithm=HashAlgorithm.NONE))],
    ids=["hashed", "head-only"],
)
def test_a_file_written_while_it_is_read_becomes_an_error_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: str, plan: ContentPlan
) -> None:
    # The OS read is the one place a write can land between the open and the end of the read,
    # so the write is made there, once, after the first piece came back.
    path = _write(tmp_path / "db.bin", _varied_bytes(10_000))
    os.utime(path, ns=(_ONE_DAY_NS, _ONE_DAY_NS))
    entry = _walked(path)
    original = getattr(os, reader)
    written: list[bool] = []

    def read_then_write(fd: int, target: object) -> object:
        piece = original(fd, target)
        if not written:
            written.append(True)
            with path.open("ab") as out:
                out.write(b"appended while read\n")
        return piece

    monkeypatch.setattr(os, reader, read_then_write)
    result = read_content(entry, plan=plan)
    assert written == [True]
    assert result.hash_state is HashState.ERROR
    assert result.error == "FileChangedError"
    assert result.content_hash is None


@pytest.mark.os_linux
def test_reading_leaves_the_file_times_alone(tmp_path: Path) -> None:
    path = _write(tmp_path / "times.txt", b"content to read\n")
    mtime_ns = path.stat().st_mtime_ns
    os.utime(path, ns=(mtime_ns - _ONE_DAY_NS, mtime_ns))
    before = path.stat()
    _read(path, ContentPlan(keep_text_under=1024))
    after = path.stat()
    assert (after.st_atime_ns, after.st_mtime_ns) == (before.st_atime_ns, before.st_mtime_ns)


@pytest.mark.os_agnostic
def test_peak_memory_does_not_grow_with_the_file_size(tmp_path: Path) -> None:
    plan = ContentPlan(chunk_bytes=65536)
    small = _write(tmp_path / "small", b"warm")
    one = tmp_path / "one_mib"
    sixteen = tmp_path / "sixteen_mib"
    one.write_bytes(_varied_bytes(1024 * 1024))
    with sixteen.open("wb") as out:
        for _ in range(16):
            out.write(_varied_bytes(1024 * 1024))
    _read(small, plan)
    peaks: list[int] = []
    for path in (one, sixteen):
        tracemalloc.start()
        try:
            record = _read(path, plan)
            peaks.append(tracemalloc.get_traced_memory()[1])
        finally:
            tracemalloc.stop()
        assert record.hash_state is HashState.HASHED
    assert all(peak < 1024 * 1024 for peak in peaks), peaks


@pytest.mark.os_agnostic
def test_reading_many_small_files_reuses_one_read_buffer_per_thread(tmp_path: Path) -> None:
    """A read buffer of ``chunk_bytes`` is allocated once per thread, not once per file."""
    chunk = 4 * 1024 * 1024
    plan = ContentPlan(chunk_bytes=chunk)
    paths = [_write(tmp_path / f"f{index}.txt", b"small file %d\n" % index) for index in range(20)]
    tracemalloc.start()
    try:
        _read(paths[0], plan)  # warm: the thread's buffer of this size exists from here on
        tracemalloc.reset_peak()
        baseline = tracemalloc.get_traced_memory()[0]
        records = [_read(path, plan) for path in paths]
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert all(record.hash_state is HashState.HASHED for record in records)
    assert peak - baseline < chunk // 4, (peak, baseline)


class _CountedReads:
    """Counts the bytes ``os.readinto`` hands the reader; *before_first* runs once, before the first read.

    The OS read is the one external edge between the open and the end of a read, so a write made
    there is the race of a live filesystem, made exact.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, before_first: Callable[[], None] | None = None) -> None:
        self.bytes = 0
        self.calls = 0
        self._original = os.readinto
        self._before_first = before_first
        monkeypatch.setattr(os, "readinto", self._readinto)

    def _readinto(self, fd: int, buffer: memoryview) -> int:
        if self.calls == 0 and self._before_first is not None:
            self._before_first()
        self.calls += 1
        count = self._original(fd, buffer)
        self.bytes += count
        return count


def _append(path: Path, data: bytes) -> Callable[[], None]:
    def append() -> None:
        with path.open("ab") as out:
            out.write(data)

    return append


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "plan",
    [
        ContentPlan(max_hash_size=1, keep_text_under=1024, chunk_bytes=4096),
        ContentPlan(algorithm=HashAlgorithm.NONE, keep_text_under=1024, chunk_bytes=4096),
    ],
    ids=["too-large-to-hash", "hash-none"],
)
def test_an_unhashed_file_growing_past_its_text_while_read_is_not_read_to_its_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: ContentPlan
) -> None:
    # Neither a hash nor the text needs the bytes past the walked size: the read stops there.
    path = _write(tmp_path / "grows.log", b"0123456789")
    entry = _walked(path)
    reads = _CountedReads(monkeypatch, before_first=_append(path, b"x" * (4 * 1024 * 1024)))
    result = read_content(entry, plan=plan)
    assert reads.bytes <= plan.chunk_bytes, reads.bytes
    assert (result.hash_state, result.error, result.text_content) == (HashState.ERROR, "FileChangedError", None)


@pytest.mark.os_agnostic
def test_an_unhashed_file_longer_than_the_text_limit_stops_once_its_text_is_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A record without a size keeps text up to the limit; past it nothing needs another byte.
    path = _write(tmp_path / "MZbig.bin", b"MZ" + b"t" * (64 * 1024 - 2))
    sized = _walked(path)
    entry = replace(sized, record=replace(sized.record, size=None))
    reads = _CountedReads(monkeypatch)
    plan = ContentPlan(algorithm=HashAlgorithm.NONE, keep_text_under=1024, chunk_bytes=4096)
    result = read_content(entry, plan=plan)
    assert reads.bytes <= plan.chunk_bytes, reads.bytes
    assert (result.hash_state, result.text_content, result.exe_type) == (HashState.DISABLED, None, ExeType.PE)


@pytest.mark.os_agnostic
def test_text_read_past_the_walked_size_is_dropped_not_kept_or_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The snapshot reserved the walked size for this text. The file is grown before the first
    # read and cut back, with its mtime restored, after it: the stats before and after agree,
    # but the bytes read are more than the reservation.
    path = _write(tmp_path / "notes.txt", b"0123456789")
    os.utime(path, ns=(_ONE_DAY_NS, _ONE_DAY_NS))
    entry = _walked(path)
    reads = _CountedReads(monkeypatch, before_first=_append(path, b"y" * 500))
    plan = ContentPlan(algorithm=HashAlgorithm.NONE, keep_text_under=1024, chunk_bytes=4096)

    reader = os.readinto

    def read_then_restore(fd: int, buffer: memoryview) -> int:
        count = reader(fd, buffer)
        os.truncate(path, 10)
        os.utime(path, ns=(_ONE_DAY_NS, _ONE_DAY_NS))
        return count

    monkeypatch.setattr(os, "readinto", read_then_restore)
    result = read_content(entry, plan=plan)
    assert reads.bytes == 510
    assert result.error is None
    assert result.text_content is None


@pytest.mark.os_linux
def test_a_proc_file_reporting_size_zero_keeps_no_text() -> None:
    # procfs reports st_size 0 and serves more bytes: the walked size reserved no text for it.
    path = "/proc/self/status"
    info = os.lstat(path)
    record = _record_from("status", info)
    assert record.size == 0
    entry = WalkedEntry(os_path=path, record=record, device=info.st_dev)
    result = read_content(entry, plan=ContentPlan(keep_text_under=1024 * 1024))
    assert result.error is None
    assert result.text_content is None


@pytest.mark.os_agnostic
def test_a_stop_set_while_a_file_is_read_ends_the_read_after_that_chunk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(tmp_path / "large.bin", _varied_bytes(1024 * 1024))
    entry = _walked(path)
    stop = threading.Event()
    reads = _CountedReads(monkeypatch)
    original = os.readinto

    def read_then_stop(fd: int, buffer: memoryview) -> int:
        count = original(fd, buffer)
        stop.set()
        return count

    monkeypatch.setattr(os, "readinto", read_then_stop)
    plan = ContentPlan(chunk_bytes=4096)
    started = time.monotonic()
    result = ContentReader(should_stop=stop.is_set)(entry, plan=plan)
    assert time.monotonic() - started < 5
    assert reads.bytes <= 2 * plan.chunk_bytes, reads.bytes
    assert (result.hash_state, result.error, result.content_hash) == (HashState.ERROR, "ReadStoppedError", None)


@pytest.mark.os_agnostic
def test_a_reader_never_asked_to_stop_reads_the_whole_file(tmp_path: Path) -> None:
    data = _varied_bytes(10_000)
    path = _write(tmp_path / "whole.bin", data)
    reader = ContentReader(should_stop=lambda: False)
    result = reader(_walked(path), plan=ContentPlan(chunk_bytes=4096))
    assert (result.hash_state, result.content_hash) == (HashState.HASHED, hashlib.sha256(data).hexdigest())


@pytest.mark.os_agnostic
def test_a_file_whose_time_lies_beyond_64_bits_is_hashed_when_unchanged(tmp_path: Path) -> None:
    path = _write(tmp_path / "future.txt", b"x")
    set_far_future_mtime_ns(path, YEAR_2300_NS)
    record = _read(path)
    assert (record.hash_state, record.error) == (HashState.HASHED, None)


@pytest.mark.os_agnostic
def test_a_time_beyond_64_bits_that_moved_after_the_walk_is_a_changed_file(tmp_path: Path) -> None:
    path = _write(tmp_path / "future.txt", b"x")
    set_far_future_mtime_ns(path, YEAR_2300_NS)
    walked = _walked(path)
    set_far_future_mtime_ns(path, YEAR_2400_NS)
    record = read_content(walked, plan=ContentPlan())
    assert (record.hash_state, record.error) == (HashState.ERROR, "FileChangedError")
