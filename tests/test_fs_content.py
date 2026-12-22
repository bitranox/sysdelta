"""The content reader: hash, executable type and kept text of one regular file."""

from __future__ import annotations

import hashlib
import os
import stat
import sys
import time
import tracemalloc
from typing import TYPE_CHECKING

import blake3
import pytest
import xxhash

from sysdelta.adapters.fs.content import read_content
from sysdelta.application.models import ContentPlan
from sysdelta.domain.enums import EntryKind, ExeType, HashAlgorithm, HashState
from sysdelta.domain.records import FileRecord, stored_time_ns

if TYPE_CHECKING:
    from pathlib import Path

_ONE_DAY_NS = 24 * 60 * 60 * 1_000_000_000


def _record_for(path: Path) -> FileRecord:
    """A FILE record for *path* as the walker would build it from ``os.lstat``."""
    info = os.lstat(path)
    kind = EntryKind.FILE if stat.S_ISREG(info.st_mode) else EntryKind.OTHER
    return FileRecord(
        rel_path=path.name,
        kind=kind,
        size=info.st_size,
        mode=info.st_mode,
        file_id=str(info.st_ino),
        mtime_ns=stored_time_ns(info.st_mtime_ns),
    )


def _write(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path


def _read(path: Path, plan: ContentPlan | None = None) -> FileRecord:
    return read_content(str(path), _record_for(path), plan=plan or ContentPlan())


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
    assert read_content(str(tmp_path / "sub"), record, plan=ContentPlan()) is record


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
    record = read_content(str(path), walked, plan=ContentPlan(keep_text_under=len(data)))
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
    record = _record_for(path)
    path.unlink()
    result = read_content(str(path), record, plan=ContentPlan(keep_text_under=1024))
    assert result.hash_state is HashState.ERROR
    assert result.error == "FileNotFoundError"
    assert (result.content_hash, result.text_content) == (None, None)


@pytest.mark.os_posix
def test_a_fifo_swapped_in_after_the_walk_returns_promptly_as_an_error(tmp_path: Path) -> None:
    if sys.platform == "win32":  # narrows os.mkfifo for the type checker; the marker skips it there
        pytest.skip("Windows has no os.mkfifo")
    path = _write(tmp_path / "swapped", b"data")
    record = _record_for(path)
    path.unlink()
    os.mkfifo(path)
    started = time.monotonic()
    result = read_content(str(path), record, plan=ContentPlan())
    assert time.monotonic() - started < 5
    assert result.hash_state is HashState.ERROR
    assert result.error == "NotRegularFileError"
    assert result.content_hash is None


@pytest.mark.os_agnostic
def test_a_file_appended_to_since_the_walk_becomes_an_error_row(tmp_path: Path) -> None:
    # Stored as HASHED, the new hash would sit beside the walk's old size and mtime, and the
    # next diff would call the file "silent": content changed, mtime kept.
    path = _write(tmp_path / "app.log", b"first line\n")
    record = _record_for(path)
    with path.open("ab") as log:
        log.write(b"second line\n")
    result = read_content(str(path), record, plan=ContentPlan(keep_text_under=1024))
    assert result.hash_state is HashState.ERROR
    assert result.error == "FileChangedError"
    assert (result.content_hash, result.text_content, result.size) == (None, None, record.size)


@pytest.mark.os_agnostic
def test_a_file_rewritten_with_the_same_size_since_the_walk_becomes_an_error_row(tmp_path: Path) -> None:
    path = _write(tmp_path / "conf.ini", b"mode=old\n")
    os.utime(path, ns=(_ONE_DAY_NS, _ONE_DAY_NS))
    record = _record_for(path)
    path.write_bytes(b"mode=new\n")
    os.utime(path, ns=(2 * _ONE_DAY_NS, 2 * _ONE_DAY_NS))
    result = read_content(str(path), record, plan=ContentPlan())
    assert result.hash_state is HashState.ERROR
    assert result.error == "FileChangedError"
    assert result.content_hash is None


@pytest.mark.os_agnostic
def test_another_file_moved_onto_the_path_becomes_an_error_row(tmp_path: Path) -> None:
    # Same size and same mtime: only the identity tells the two files apart. The first file is
    # kept under another name, so the new one cannot reuse its inode.
    path = _write(tmp_path / "f.txt", b"inside\n")
    os.utime(path, ns=(_ONE_DAY_NS, _ONE_DAY_NS))
    record = _record_for(path)
    path.rename(tmp_path / "kept-aside.txt")
    other = _write(tmp_path / "other.txt", b"outside")
    os.utime(other, ns=(_ONE_DAY_NS, _ONE_DAY_NS))
    other.rename(path)
    result = read_content(str(path), record, plan=ContentPlan(keep_text_under=1024))
    assert result.hash_state is HashState.ERROR
    assert result.error == "FileReplacedError"
    assert (result.content_hash, result.text_content) == (None, None)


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
    record = _record_for(path)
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
    result = read_content(str(path), record, plan=plan)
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
