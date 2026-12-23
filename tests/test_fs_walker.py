"""The scandir walker of ``sysdelta.adapters.fs.walker``: rows, metadata, errors and memory."""

from __future__ import annotations

import errno
import gc
import hashlib
import os
import stat
import struct
import sys
import tracemalloc
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fs_walk_helpers import (
    INT64_MAX,
    composed_name_finds_decomposed,
    decomposed_names_survive,
    ignore_self_path,
    make_files,
    make_junction,
    names_fold_case,
    own_entries,
    root_of,
    set_far_future_times,
    walk_items,
    walk_records,
)

from sysdelta.adapters.fs.walker import make_walker, walk_files
from sysdelta.application.models import WalkPlan
from sysdelta.domain.enums import EntryKind, HashState, OwnRole
from sysdelta.domain.records import OwnEntry

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from sysdelta.application.ports import ReportingWalkFiles, WalkFiles

    # Static conformance: the adapters satisfy the port they implement.
    _assert_walk_files: WalkFiles = walk_files
    _assert_made_walker: WalkFiles = make_walker()

_NO_SYMLINKS_ON_WINDOWS = pytest.mark.skipif(
    sys.platform == "win32", reason="creating a symlink needs a privilege on Windows"
)


@pytest.mark.os_agnostic
def test_a_directory_row_follows_its_own_entries_and_precedes_its_subdirectories(tmp_path: Path) -> None:
    # The row waits for the end of its listing, so an error part-way can still be set on it.
    make_files(tmp_path, "a.txt", "sub/b.txt")
    items = walk_items(tmp_path)
    order = [item.record.rel_path for item in items]
    assert order.index("a.txt") < order.index(".") < order.index("sub/b.txt")
    root_item = items[order.index(".")]
    record = root_item.record
    assert record.rel_path == "."
    assert record.kind is EntryKind.DIR
    assert root_item.os_path == root_of(tmp_path).os_path
    assert record.error is None


@pytest.mark.os_agnostic
def test_files_directories_and_nested_entries_are_recorded_with_slash_paths(tmp_path: Path) -> None:
    make_files(tmp_path, "top.txt", "sub/deep/file.txt")
    records = walk_records(tmp_path)
    assert set(records) == {".", "top.txt", "sub", "sub/deep", "sub/deep/file.txt"}
    assert records["sub/deep/file.txt"].kind is EntryKind.FILE
    assert records["sub/deep/file.txt"].size == 1
    assert records["sub/deep"].kind is EntryKind.DIR
    assert records["sub/deep"].size is None


@pytest.mark.os_agnostic
def test_every_row_carries_times_file_id_and_link_count(tmp_path: Path) -> None:
    make_files(tmp_path, "f.txt")
    record = walk_records(tmp_path)["f.txt"]
    expected = os.lstat(tmp_path / "f.txt")
    assert record.mtime_ns == expected.st_mtime_ns
    assert record.atime_ns is not None
    assert record.nlink == 1
    assert record.file_id == str(expected.st_ino)


@pytest.mark.os_agnostic
def test_the_walker_sets_no_content_fields(tmp_path: Path) -> None:
    make_files(tmp_path, "a.txt", "sub/b.txt")
    records = walk_records(tmp_path)
    assert set(records) == {".", "a.txt", "sub", "sub/b.txt"}
    for record in records.values():
        assert record.hash_state is HashState.NOT_APPLICABLE
        assert record.content_hash is None
        assert record.exe_type is None
        assert record.text_content is None


@pytest.mark.os_agnostic
def test_each_item_carries_the_path_to_open(tmp_path: Path) -> None:
    make_files(tmp_path, "a.txt", "sub/b.txt", "sub/deep/c.txt")
    (tmp_path / "sub" / "b.txt").write_text("longer", encoding="utf-8")
    files = [item for item in walk_items(tmp_path) if item.record.kind is EntryKind.FILE]
    assert len(files) == 3
    for item in files:
        assert os.lstat(item.os_path).st_size == item.record.size


@pytest.mark.os_agnostic
def test_each_item_carries_the_device_the_content_read_compares(tmp_path: Path) -> None:
    # The content read refuses a descriptor whose (st_dev, st_ino) is not the walked one, so the
    # device must be the one the same stat call as the inode reported, on Windows too.
    make_files(tmp_path, "a.txt", "sub/b.txt")
    items = {item.record.rel_path: item for item in walk_items(tmp_path)}
    assert items["."].device == tmp_path.stat().st_dev
    for rel_path in ("a.txt", "sub", "sub/b.txt"):
        item = items[rel_path]
        info = os.lstat(item.os_path)
        assert (item.device, item.record.file_id) == (info.st_dev, str(info.st_ino)), rel_path


@pytest.mark.os_agnostic
@_NO_SYMLINKS_ON_WINDOWS
def test_a_symlink_loop_is_recorded_once_and_not_followed(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    make_files(tree, "a.txt")
    (tree / "loop").symlink_to(tree, target_is_directory=True)
    records = walk_records(tree)
    assert records["loop"].kind is EntryKind.SYMLINK
    assert records["loop"].link_target == str(tree)
    assert not [key for key in records if key.startswith("loop/")]


@pytest.mark.os_agnostic
@_NO_SYMLINKS_ON_WINDOWS
def test_a_directory_swapped_for_a_symlink_after_it_was_listed_is_not_followed(tmp_path: Path) -> None:
    # The walk is lazy: the root's row comes after the root's listing has pushed "sub", and
    # before "sub" is listed, so swapping it there is the race of a live filesystem, made exact.
    tree = tmp_path / "tree"
    make_files(tree, "a.txt", "sub/inside.txt")
    outside = tmp_path / "outside"
    make_files(outside, "secret.txt")
    walker = make_walker()
    rows: dict[str, str | None] = {}
    for item in walker(root_of(tree), plan=WalkPlan(), on_boundary=lambda _path: None, on_self_path=ignore_self_path):
        record = item.record
        rows[record.rel_path] = record.error
        if record.rel_path == ".":
            (tree / "sub").rename(tmp_path / "moved-away")
            (tree / "sub").symlink_to(outside, target_is_directory=True)

    assert not [key for key in rows if key.startswith("sub/")]
    assert rows["sub"] == "DirectoryChangedError"


@pytest.mark.os_agnostic
def test_a_directory_replaced_by_another_after_it_was_listed_is_not_listed(tmp_path: Path) -> None:
    # A directory moved into the old one's place is not the directory whose row was recorded,
    # so its entries would sit under a row describing something else.
    tree = tmp_path / "tree"
    make_files(tree, "sub/inside.txt")
    make_files(tmp_path, "other/elsewhere.txt")
    walker = make_walker()
    rows: dict[str, str | None] = {}
    for item in walker(root_of(tree), plan=WalkPlan(), on_boundary=lambda _path: None, on_self_path=ignore_self_path):
        record = item.record
        rows[record.rel_path] = record.error
        if record.rel_path == ".":
            (tree / "sub").rename(tmp_path / "moved-away")
            (tmp_path / "other").rename(tree / "sub")

    assert not [key for key in rows if key.startswith("sub/")]
    assert rows["sub"] == "DirectoryChangedError"


@pytest.mark.os_agnostic
def test_an_unchanged_directory_is_still_listed_after_the_identity_check(tmp_path: Path) -> None:
    # Liveness of the two tests above: the same walk with nothing swapped lists "sub".
    make_files(tmp_path, "sub/inside.txt")
    records = walk_records(tmp_path)
    assert records["sub"].error is None
    assert "sub/inside.txt" in records


@pytest.mark.os_agnostic
@_NO_SYMLINKS_ON_WINDOWS
def test_a_symlink_to_a_file_keeps_the_file_out_of_the_symlink_row(tmp_path: Path) -> None:
    make_files(tmp_path, "real.txt")
    (tmp_path / "link").symlink_to(tmp_path / "real.txt")
    record = walk_records(tmp_path)["link"]
    assert record.kind is EntryKind.SYMLINK
    assert record.size is None


@pytest.mark.os_posix
def test_an_unlistable_directory_is_a_row_with_an_error_and_the_walk_goes_on(tmp_path: Path) -> None:
    if sys.platform == "win32":  # narrows os.geteuid for the type checker; the marker skips it there
        pytest.skip("Windows has no os.geteuid")
    if os.geteuid() == 0:
        pytest.skip("root reads through mode 000")
    make_files(tmp_path, "locked/inside.txt", "sibling.txt")
    locked = tmp_path / "locked"
    locked.chmod(0)
    try:
        records = walk_records(tmp_path)
    finally:
        locked.chmod(stat.S_IRWXU)
    assert records["locked"].kind is EntryKind.DIR
    assert records["locked"].error == "PermissionError"
    assert "locked/inside.txt" not in records
    assert records["sibling.txt"].error is None


@pytest.mark.os_posix
def test_a_fifo_is_recorded_as_other(tmp_path: Path) -> None:
    if sys.platform == "win32":  # narrows os.mkfifo for the type checker; the marker skips it there
        pytest.skip("Windows has no os.mkfifo")
    os.mkfifo(tmp_path / "pipe")
    record = walk_records(tmp_path)["pipe"]
    assert record.kind is EntryKind.OTHER
    assert record.size is None
    assert record.error is None


@pytest.mark.os_posix
def test_posix_metadata_is_recorded(tmp_path: Path) -> None:
    make_files(tmp_path, "f.txt")
    expected = os.lstat(tmp_path / "f.txt")
    record = walk_records(tmp_path)["f.txt"]
    assert record.mode == expected.st_mode
    assert record.uid == expected.st_uid
    assert record.gid == expected.st_gid
    assert record.ctime_ns == expected.st_ctime_ns
    assert record.nlink == expected.st_nlink
    assert record.file_id == str(expected.st_ino)
    assert record.win_attributes is None
    assert record.reparse_tag is None


@pytest.mark.os_windows
def test_windows_metadata_is_recorded(tmp_path: Path) -> None:
    make_files(tmp_path, "f.txt")
    record = walk_records(tmp_path)["f.txt"]
    assert record.win_attributes is not None
    assert record.reparse_tag is not None
    assert (record.mode, record.uid, record.gid, record.owner, record.group, record.ctime_ns) == (None,) * 6


@pytest.mark.os_linux
def test_an_undecodable_file_name_is_recorded_escaped(tmp_path: Path) -> None:
    fd = os.open(os.fsencode(tmp_path) + b"/bad\xff", os.O_CREAT | os.O_WRONLY, 0o600)
    os.close(fd)
    make_files(tmp_path, "good.txt")
    items = {item.record.rel_path: item for item in walk_items(tmp_path)}
    bad = items["bad\\udcff"]
    assert os.lstat(bad.os_path).st_size == 0
    assert bad.record.name_key == "626164ff"
    assert items["good.txt"].record.name_key is None


@pytest.mark.os_linux
def test_a_child_of_an_undecodable_directory_has_a_name_key(tmp_path: Path) -> None:
    directory = os.fsencode(tmp_path) + b"/d\xff"
    # fsdecode keeps the undecodable byte as a surrogate, which mkdir encodes back to b"\xff".
    Path(os.fsdecode(directory)).mkdir()
    os.close(os.open(directory + b"/x", os.O_CREAT | os.O_WRONLY, 0o600))
    records = walk_records(tmp_path)
    assert records["d\\udcff"].name_key == "64ff"
    assert records["d\\udcff/x"].name_key == "64ff2f78"


_NO_ACL_REASON = (
    "this filesystem does not store POSIX ACL xattrs, or the named user id is not mapped in this user namespace"
)


def _extended_acl(named_uid: int) -> bytes:
    """An extended POSIX ACL xattr value (version 2); a three-entry ACL is folded into the mode."""
    entries = (
        (0x01, 6, 0xFFFFFFFF),
        (0x02, 7, named_uid),
        (0x04, 4, 0xFFFFFFFF),
        (0x10, 7, 0xFFFFFFFF),
        (0x20, 4, 0xFFFFFFFF),
    )
    return struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *entry) for entry in entries)


def _assert_acl_recorded(tmp_path: Path, named_uid: int) -> None:
    if sys.platform != "linux":  # narrows os.setxattr for the type checker; the marker skips it elsewhere
        pytest.skip("POSIX ACL xattrs are read on Linux only")
    make_files(tmp_path, "acl.txt", "plain.txt")
    target = tmp_path / "acl.txt"
    try:
        os.setxattr(target, "system.posix_acl_access", _extended_acl(named_uid))
        stored = os.getxattr(target, "system.posix_acl_access")
    except OSError:
        pytest.skip(_NO_ACL_REASON)
    records = walk_records(tmp_path)
    assert records["acl.txt"].acl_hash == hashlib.sha256(stored).hexdigest()
    assert records["acl.txt"].acl_text == f"u::rw-,u:{named_uid}:rwx,g::r--,m::rwx,o::r--"
    assert (records["plain.txt"].acl_hash, records["plain.txt"].acl_text) == (None, None)


@pytest.mark.os_linux
def test_a_posix_acl_is_hashed_and_rendered(tmp_path: Path) -> None:
    _assert_acl_recorded(tmp_path, 12345)


@pytest.mark.os_linux
def test_a_posix_acl_naming_the_current_user_is_hashed_and_rendered(tmp_path: Path) -> None:
    # The id of the running user is mapped in every user namespace the test can run in, so
    # this arm runs where an unmapped id 12345 makes the kernel refuse the xattr.
    if sys.platform != "linux":  # narrows os.getuid for the type checker; the marker skips it elsewhere
        pytest.skip("POSIX ACL xattrs are read on Linux only")
    _assert_acl_recorded(tmp_path, os.getuid())


@pytest.mark.os_agnostic
def test_one_file_system_records_a_foreign_directory_without_descending(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    make_files(tree, "other/inside.txt", "home/kept.txt")
    other = str(tree / "other")

    def device_of(path: str, result: os.stat_result) -> int:
        return result.st_dev + 1 if path == other else result.st_dev

    walker = make_walker(device_of=device_of)
    records = walk_records(tree, walker=walker, plan=WalkPlan(one_file_system=True))
    assert records["other"].kind is EntryKind.DIR
    assert "other/inside.txt" not in records
    assert "home/kept.txt" in records
    assert "other/inside.txt" in walk_records(tree, walker=walker)


@pytest.mark.os_agnostic
def test_one_file_system_reports_each_directory_it_does_not_descend_into(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    make_files(tree, "other/inside.txt", "deep/mnt/x.txt", "home/kept.txt")
    foreign = {str(tree / "other"), str(tree / "deep" / "mnt")}

    def device_of(path: str, result: os.stat_result) -> int:
        return result.st_dev + 1 if path in foreign else result.st_dev

    walker = make_walker(device_of=device_of)
    reported: list[str] = []
    items = list(
        walker(
            root_of(tree),
            plan=WalkPlan(one_file_system=True),
            on_boundary=reported.append,
            on_self_path=ignore_self_path,
        )
    )

    assert sorted(reported) == sorted(foreign)
    assert len(items) == len(walk_records(tree, walker=walker, plan=WalkPlan(one_file_system=True)))
    unrestricted: list[str] = []
    list(walker(root_of(tree), plan=WalkPlan(), on_boundary=unrestricted.append, on_self_path=ignore_self_path))
    assert unrestricted == []


@pytest.mark.os_agnostic
def test_skip_paths_remove_an_entry(tmp_path: Path) -> None:
    make_files(tmp_path, "out.sdsnap", "keep.txt", "skipdir/inner.txt", "other/out.sdsnap")
    skip = (str(tmp_path / "out.sdsnap"), str(tmp_path / "skipdir"))

    records = walk_records(tmp_path, plan=WalkPlan(skip_paths=skip))

    assert "out.sdsnap" not in records
    assert "skipdir" not in records
    assert "skipdir/inner.txt" not in records
    assert "keep.txt" in records
    assert "other/out.sdsnap" in records


@pytest.mark.os_agnostic
def test_a_skip_path_matches_without_case_on_a_case_insensitive_root(tmp_path: Path) -> None:
    # On a filesystem that ignores case the file listed as Out.SDSNAP IS the output out.sdsnap.
    if not names_fold_case(tmp_path):
        pytest.skip("this filesystem compares case, so Out.SDSNAP is not the output")
    make_files(tmp_path, "Out.SDSNAP", "keep.txt")

    records = walk_records(tmp_path, plan=WalkPlan(skip_paths=(str(tmp_path / "out.sdsnap"),)), ignore_case=True)

    assert "Out.SDSNAP" not in records
    assert "keep.txt" in records


#: A name a partial file of ``out.sdsnap`` has: ``<output>.<16 hex>.partial``.
_PARTIAL_NAME = "out.sdsnap.0123456789abcdef.partial"

#: The run's own partial file of ``out.sdsnap`` in the tests of case and Unicode variants.
_OWN_PARTIAL = "out.sdsnap.fedcba9876543210.partial"


@pytest.mark.os_agnostic
def test_a_case_variant_of_the_output_is_recorded_on_a_case_sensitive_filesystem(tmp_path: Path) -> None:
    # A root taken as case-insensitive (--ignore-case) on a filesystem that compares case: the
    # variants are the user's own files, not the run's output or partial file.
    if names_fold_case(tmp_path):
        pytest.skip("this filesystem ignores case, so a case variant is the output itself")
    variant_partial = _OWN_PARTIAL.upper()
    make_files(tmp_path, "out.sdsnap", _OWN_PARTIAL, "OUT.SDSNAP/inner.txt", variant_partial)
    skip = (str(tmp_path / "out.sdsnap"), str(tmp_path / _OWN_PARTIAL))

    records = walk_records(tmp_path, plan=WalkPlan(skip_paths=skip), ignore_case=True)

    assert sorted(name for name in records if name.casefold().startswith("out.")) == sorted(
        ["OUT.SDSNAP", "OUT.SDSNAP/inner.txt", variant_partial]
    )
    assert records["OUT.SDSNAP"].kind is EntryKind.DIR


@pytest.mark.os_agnostic
def test_a_case_variant_is_recorded_while_the_output_does_not_exist(tmp_path: Path) -> None:
    if names_fold_case(tmp_path):
        pytest.skip("this filesystem ignores case, so a case variant is the output itself")
    make_files(tmp_path, "OUT.SDSNAP")

    records = walk_records(tmp_path, plan=WalkPlan(skip_paths=(str(tmp_path / "out.sdsnap"),)), ignore_case=True)

    assert "OUT.SDSNAP" in records
    assert records["OUT.SDSNAP"].kind is EntryKind.FILE


@pytest.mark.os_agnostic
@pytest.mark.parametrize("variant", ["case", "unicode"])
def test_a_variant_name_that_is_the_own_file_itself_is_left_out(tmp_path: Path, variant: str) -> None:
    # A second name of the output (a hard link) stands for what a filesystem that ignores case or
    # Unicode form gives: a listed name that differs from the given one but names the same file.
    if variant == "case":
        if names_fold_case(tmp_path):
            pytest.skip("this filesystem ignores case, so the second name cannot be made")
        given, listed = "out.sdsnap", "OUT.SDSNAP"
    else:
        if not decomposed_names_survive(tmp_path) or composed_name_finds_decomposed(tmp_path):
            pytest.skip("this filesystem does not keep composed and decomposed names apart")
        given, listed = "caf" + chr(0xE9) + ".sdsnap", "cafe" + chr(0x301) + ".sdsnap"
    make_files(tmp_path, given, "keep.txt")
    (tmp_path / listed).hardlink_to(tmp_path / given)

    records = walk_records(tmp_path, plan=WalkPlan(skip_paths=(str(tmp_path / given),)), ignore_case=True)

    assert sorted(records) == [".", "keep.txt"]


@pytest.mark.os_agnostic
def test_a_file_that_differs_from_the_output_only_in_unicode_form_is_recorded(tmp_path: Path) -> None:
    # On a filesystem that keeps the composed and the decomposed spelling apart they are two files.
    if not decomposed_names_survive(tmp_path) or composed_name_finds_decomposed(tmp_path):
        pytest.skip("this filesystem does not keep composed and decomposed names apart")
    nfc, nfd = "caf" + chr(0xE9), "cafe" + chr(0x301)
    make_files(tmp_path, f"{nfc}.sdsnap", f"{nfc}.{_OWN_PARTIAL[4:]}", f"{nfd}.sdsnap")
    skip = (str(tmp_path / f"{nfc}.sdsnap"), str(tmp_path / f"{nfc}.{_OWN_PARTIAL[4:]}"))

    records = walk_records(tmp_path, plan=WalkPlan(skip_paths=skip))

    assert [name for name in records if name.startswith("caf")] == [f"{nfd}.sdsnap"]


@pytest.mark.os_agnostic
def test_a_partial_named_file_that_is_not_a_skip_path_is_recorded(tmp_path: Path) -> None:
    # Anyone who may write into a root could otherwise hide a file by naming it like a partial
    # file of an output; only the run's own output and own partial file (its skip paths) are left out.
    own_partial = "out.sdsnap.fedcba9876543210.partial"
    make_files(tmp_path, "out.sdsnap", own_partial, _PARTIAL_NAME, "keep.txt")
    skip = (str(tmp_path / "out.sdsnap"), str(tmp_path / own_partial))

    records = walk_records(tmp_path, plan=WalkPlan(skip_paths=skip))

    assert sorted(name for name in records if name.startswith(("out.", "keep"))) == ["keep.txt", _PARTIAL_NAME]
    assert records[_PARTIAL_NAME].kind is EntryKind.FILE


@pytest.mark.os_agnostic
def test_a_directory_named_like_a_partial_file_is_recorded_and_descended(tmp_path: Path) -> None:
    make_files(tmp_path, "out.sdsnap", f"{_PARTIAL_NAME}/inner.txt")

    records = walk_records(tmp_path, plan=WalkPlan(skip_paths=(str(tmp_path / "out.sdsnap"),)))

    assert sorted(name for name in records if name.startswith("out.")) == [_PARTIAL_NAME, f"{_PARTIAL_NAME}/inner.txt"]
    assert records[_PARTIAL_NAME].kind is EntryKind.DIR


@pytest.mark.os_posix
def test_a_symlink_named_like_a_partial_file_is_recorded(tmp_path: Path) -> None:
    # Creating a symlink on Windows needs a privilege a test cannot assume.
    make_files(tmp_path, "out.sdsnap", "keep.txt")
    (tmp_path / _PARTIAL_NAME).symlink_to(tmp_path / "keep.txt")

    records = walk_records(tmp_path, plan=WalkPlan(skip_paths=(str(tmp_path / "out.sdsnap"),)))

    assert _PARTIAL_NAME in records
    assert records[_PARTIAL_NAME].kind is EntryKind.SYMLINK


@pytest.mark.os_posix
def test_a_skip_path_spelled_through_a_symlink_still_removes_the_entry(tmp_path: Path) -> None:
    # Creating a symlink on Windows needs a privilege a test cannot assume.
    real = tmp_path / "real"
    make_files(real, "out.sdsnap", "out.sdsnap.1a2b.partial", "keep.txt")
    (tmp_path / "link").symlink_to(real, target_is_directory=True)
    skip = (str(tmp_path / "link" / "out.sdsnap"), str(tmp_path / "link" / "out.sdsnap.1a2b.partial"))

    records = walk_records(real, plan=WalkPlan(skip_paths=skip))

    assert "out.sdsnap" not in records
    assert "out.sdsnap.1a2b.partial" not in records
    assert "keep.txt" in records


@pytest.mark.os_agnostic
def test_an_output_listed_in_decomposed_form_is_left_out_with_its_partial_files(tmp_path: Path) -> None:
    # The user types the composed (NFC) name; a filesystem may list it decomposed (NFD). Only
    # where the composed spelling finds the decomposed file (APFS, HFS+) are the listed files the
    # output and its partial file; elsewhere they are a user's files and are recorded (see
    # test_a_file_that_differs_from_the_output_only_in_unicode_form_is_recorded).
    if not decomposed_names_survive(tmp_path) or not composed_name_finds_decomposed(tmp_path):
        pytest.skip("on this filesystem the composed name does not find the decomposed file")
    nfc, nfd = "caf" + chr(0xE9), "cafe" + chr(0x301)
    make_files(tmp_path, f"{nfd}.sdsnap", f"{nfd}.sdsnap.0123456789abcdef.partial", "cafe.sdsnap")
    # The skip paths are what snap gives: the output and its own partial file, both as typed.
    skip = (str(tmp_path / f"{nfc}.sdsnap"), str(tmp_path / f"{nfc}.sdsnap.0123456789abcdef.partial"))

    records = walk_records(tmp_path, plan=WalkPlan(skip_paths=skip))

    assert [name for name in records if name.startswith("caf")] == ["cafe.sdsnap"]


@pytest.mark.os_posix
def test_the_walk_reports_how_it_spells_a_skip_path_reached_through_a_symlink(tmp_path: Path) -> None:
    # Creating a symlink on Windows needs a privilege a test cannot assume.
    real = tmp_path / "real"
    make_files(real, "keep.txt")
    (tmp_path / "link").symlink_to(real, target_is_directory=True)
    skip = str(tmp_path / "link" / "out.sdsnap")
    elsewhere = str(tmp_path / "out.sdsnap")
    seen: list[tuple[str, str]] = []

    list(
        walk_files(
            root_of(real),
            plan=WalkPlan(skip_paths=(skip, elsewhere)),
            on_boundary=lambda _path: None,
            on_self_path=lambda path, spelled: seen.append((path, spelled)),
        )
    )

    assert seen == [(skip, str(Path(root_of(real).os_path) / "out.sdsnap"))]


@pytest.mark.os_agnostic
def test_the_walk_keeps_the_given_case_of_a_skip_path_on_a_case_insensitive_root(tmp_path: Path) -> None:
    make_files(tmp_path, "keep.txt")
    skip = str(tmp_path / "Out.SDSNAP")
    seen: list[tuple[str, str]] = []
    root = root_of(tmp_path, ignore_case=True)

    list(
        walk_files(
            root,
            plan=WalkPlan(skip_paths=(skip,)),
            on_boundary=lambda _path: None,
            on_self_path=lambda path, spelled: seen.append((path, spelled)),
        )
    )

    assert seen == [(skip, str(Path(root.os_path) / "Out.SDSNAP"))]


def _own_file(rel_path: str, name_key: str | None = None) -> OwnEntry:
    return OwnEntry(rel_path=rel_path, name_key=name_key, role=OwnRole.FILE)


def _own_folder(rel_path: str, name_key: str | None = None) -> OwnEntry:
    return OwnEntry(rel_path=rel_path, name_key=name_key, role=OwnRole.FOLDER)


@pytest.mark.os_agnostic
def test_the_walk_reports_the_output_and_its_folder_as_own_entries(tmp_path: Path) -> None:
    make_files(tmp_path, f"d/{_OWN_PARTIAL}", f"d/{_PARTIAL_NAME}", "d/e/keep.txt", "out.sdsnap")

    found = own_entries(root_of(tmp_path), tmp_path / "d" / "out.sdsnap", tmp_path / "d" / _OWN_PARTIAL)

    assert found == [_own_folder("d"), _own_file("d/out.sdsnap")]


@pytest.mark.os_agnostic
def test_the_root_itself_is_the_own_folder_of_an_output_directly_below_it(tmp_path: Path) -> None:
    make_files(tmp_path, "keep.txt")

    found = own_entries(root_of(tmp_path), tmp_path / "out.sdsnap", tmp_path / _OWN_PARTIAL)

    assert found == [_own_folder("."), _own_file("out.sdsnap")]


@pytest.mark.os_posix
def test_an_output_through_a_link_is_an_own_entry_where_the_walk_finds_its_folder(tmp_path: Path) -> None:
    # Creating a symlink on Windows needs a privilege a test cannot assume.
    make_files(tmp_path, "real/keep.txt")
    (tmp_path / "link").symlink_to(tmp_path / "real", target_is_directory=True)

    assert own_entries(root_of(tmp_path), tmp_path / "link" / "out.sdsnap") == [
        _own_folder("real"),
        _own_file("real/out.sdsnap"),
    ]


@pytest.mark.os_agnostic
def test_an_own_folder_that_is_not_entered_is_still_reported(tmp_path: Path) -> None:
    make_files(tmp_path, "mnt/keep.txt")
    mount = str(Path(root_of(tmp_path).os_path) / "mnt")

    def device_of(path: str, result: os.stat_result) -> int:
        return result.st_dev + 1 if path == mount else result.st_dev

    found = own_entries(
        root_of(tmp_path),
        tmp_path / "mnt" / "out.sdsnap",
        walker=make_walker(device_of=device_of),
        one_file_system=True,
    )

    assert found == [_own_folder("mnt"), _own_file("mnt/out.sdsnap")]


@pytest.mark.os_agnostic
def test_an_own_folder_that_cannot_be_listed_is_still_reported(tmp_path: Path) -> None:
    make_files(tmp_path, "keep.txt")

    def denied(path: str, _identity: tuple[int, int]) -> Generator[os.DirEntry[str]]:
        raise PermissionError(errno.EACCES, "denied", path)
        yield

    found = own_entries(root_of(tmp_path), tmp_path / "out.sdsnap", walker=make_walker(list_directory=denied))

    assert found == [_own_folder("."), _own_file("out.sdsnap")]


@pytest.mark.os_agnostic
def test_an_excluded_folder_of_the_output_is_no_own_entry(tmp_path: Path) -> None:
    make_files(tmp_path, "d/keep.txt")
    found: list[OwnEntry] = []
    plan = WalkPlan(excludes=("d/",), skip_paths=(str(tmp_path / "d" / "out.sdsnap"),))

    list(walk_files(root_of(tmp_path), plan=plan, on_own_entry=found.append))

    assert found == []


@pytest.mark.os_linux
def test_the_own_entries_of_a_folder_name_that_is_not_text_carry_the_raw_name(tmp_path: Path) -> None:
    # Only Linux filesystems store a name that is not valid UTF-8.
    folder = tmp_path / os.fsdecode(b"d\xff")
    folder.mkdir()

    assert own_entries(root_of(tmp_path), folder / "out.sdsnap") == [
        _own_folder("d\\udcff", b"d\xff".hex()),
        _own_file("d\\udcff/out.sdsnap", b"d\xff/out.sdsnap".hex()),
    ]


@pytest.mark.os_agnostic
def test_an_output_named_like_a_partial_file_is_an_own_entry(tmp_path: Path) -> None:
    make_files(tmp_path, "keep.txt")

    assert own_entries(root_of(tmp_path), tmp_path / _PARTIAL_NAME) == [_own_folder("."), _own_file(_PARTIAL_NAME)]


def _listing_without(*names: str, fail_after: bool = False) -> ReportingWalkFiles:
    """A walker whose listings leave out *names*.

    With a second name of a file (a hard link) it stands for a filesystem that ignores case or
    Unicode form: the name asked for finds the file, and the listing gives only another spelling.
    """

    def list_directory(path: str, _identity: tuple[int, int]) -> Generator[os.DirEntry[str]]:
        with os.scandir(path) as entries:
            yield from sorted((entry for entry in entries if entry.name not in names), key=lambda entry: entry.name)
        if fail_after:
            raise PermissionError(errno.EACCES, "denied", path)

    return make_walker(list_directory=list_directory)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("given", "listed", "own"),
    [
        pytest.param(_OWN_PARTIAL, ("OUT" + _OWN_PARTIAL[3:],), ["OUT.sdsnap"], id="own-partial"),
        pytest.param("out.sdsnap", ("Out.sdsnap",), ["Out.sdsnap"], id="replaced-output"),
        pytest.param("out.sdsnap", ("Out.sdsnap", "out.sdsnap"), [], id="hard-link"),
        pytest.param("out.sdsnap", ("OUT.sdsnap", "Out.sdsnap"), [], id="two-variants"),
    ],
)
def test_the_name_the_disk_lists_the_output_under_is_an_own_entry_too(
    tmp_path: Path, given: str, listed: tuple[str, ...], own: list[str]
) -> None:
    if names_fold_case(tmp_path):
        pytest.skip("this filesystem ignores case, so the second name cannot be made")
    make_files(tmp_path, given)
    for name in listed:
        if name != given:
            (tmp_path / name).hardlink_to(tmp_path / given)
    walker = _listing_without(*({given} - set(listed)))
    root = root_of(tmp_path, ignore_case=True)

    found = own_entries(root, tmp_path / "out.sdsnap", tmp_path / _OWN_PARTIAL, walker=walker)

    assert found == [_own_folder("."), _own_file("out.sdsnap"), *map(_own_file, own)]


@pytest.mark.os_agnostic
def test_a_listing_that_fails_names_no_other_spelling_of_the_output(tmp_path: Path) -> None:
    # The part that was not read may hold the exact name, and the other one then is a hard link.
    if names_fold_case(tmp_path):
        pytest.skip("this filesystem ignores case, so the second name cannot be made")
    make_files(tmp_path, "out.sdsnap")
    (tmp_path / "Out.sdsnap").hardlink_to(tmp_path / "out.sdsnap")
    walker = _listing_without("out.sdsnap", fail_after=True)

    found = own_entries(root_of(tmp_path, ignore_case=True), tmp_path / "out.sdsnap", walker=walker)

    assert found == [_own_folder("."), _own_file("out.sdsnap")]


@pytest.mark.os_agnostic
def test_pending_work_does_not_grow_with_the_file_count(tmp_path: Path) -> None:
    make_files(tmp_path / "warm", "a.txt", "s/b.txt")
    for _ in walk_files(root_of(tmp_path / "warm"), plan=WalkPlan()):
        pass
    big = tmp_path / "big"
    big.mkdir()
    for number in range(2000):
        (big / f"file-{number:05d}.txt").write_bytes(b"")
    root = root_of(big)
    gc.collect()
    tracemalloc.start()
    try:
        count = 0
        for _ in walk_files(root, plan=WalkPlan()):
            count += 1
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert count == 2001
    assert peak < 2 * 1024 * 1024


@pytest.mark.os_agnostic
def test_a_time_beyond_64_bits_is_recorded_exactly(tmp_path: Path) -> None:
    make_files(tmp_path, "future.txt", "plain.txt")
    set_far_future_times(tmp_path / "future.txt")
    info = (tmp_path / "future.txt").stat()

    records = walk_records(tmp_path)

    future = records["future.txt"]
    assert (future.mtime_ns, future.atime_ns) == (info.st_mtime_ns, info.st_atime_ns)
    assert future.mtime_ns is not None
    assert future.mtime_ns > INT64_MAX
    assert future.error is None
    assert future.size == 1
    assert records["plain.txt"].mtime_ns is not None


def _listing_failing_in(
    directory: Path, *, after: int
) -> Callable[[str, tuple[int, int]], Generator[os.DirEntry[str]]]:
    """A directory listing that raises EIO in *directory* after *after* entries, like a disk error."""
    failing = str(directory)

    def list_directory(path: str, _identity: tuple[int, int]) -> Generator[os.DirEntry[str]]:
        with os.scandir(path) as entries:
            for number, entry in enumerate(entries):
                if path == failing and number == after:
                    raise OSError(errno.EIO, "Input/output error")
                yield entry

    return list_directory


@pytest.mark.os_agnostic
def test_an_error_while_listing_a_directory_marks_its_row_and_the_walk_goes_on(tmp_path: Path) -> None:
    make_files(tmp_path, "bad/one.txt", "bad/two.txt", "bad/three.txt", "good/a.txt", "good/b.txt", "top.txt")
    walker = make_walker(list_directory=_listing_failing_in(tmp_path / "bad", after=1))

    records = walk_records(tmp_path, walker=walker)

    assert records["bad"].error == "OSError"
    assert records["bad"].kind is EntryKind.DIR
    assert len([name for name in records if name.startswith("bad/")]) == 1
    assert {"good/a.txt", "good/b.txt", "top.txt"} <= set(records)
    assert records["."].error is None
    assert records["good"].error is None


@pytest.mark.os_agnostic
def test_the_walker_reports_nothing_when_called_with_the_pinned_signature(tmp_path: Path) -> None:
    # on_boundary and on_self_path are optional keywords with a no-op default.
    (tmp_path / "mnt").mkdir()
    (tmp_path / "mnt" / "hidden.txt").write_text("x", encoding="utf-8")
    foreign = str(tmp_path / "mnt")

    def device_of(path: str, result: os.stat_result) -> int:
        return result.st_dev + 1 if path == foreign else result.st_dev

    walker = make_walker(device_of=device_of)
    items = list(walker(root_of(tmp_path), plan=WalkPlan(one_file_system=True, skip_paths=(str(tmp_path / "x"),))))

    assert sorted(item.record.rel_path for item in items) == [".", "mnt"]


def _mountinfo_path(path: Path) -> str:
    """*path* as ``/proc/self/mountinfo`` writes a mount point: space, tab, newline, backslash escaped."""
    escapes = {"\\": "\\134", " ": "\\040", "\t": "\\011", "\n": "\\012"}
    return "".join(escapes.get(char, char) for char in str(path))


#: A device number no real directory of the test tree has, for the fake pseudo mount.
_PSEUDO_MINOR = 4242


def _walker_with_a_mount_at(mount_point: Path, fs_type: str) -> ReportingWalkFiles:
    """The real walker, reading a mount table that mounts *fs_type* at *mount_point*.

    The directory at *mount_point* and everything below it are reported on the fake mount's
    device, as a real mount there would be.
    """
    # The tests using it are POSIX-only; Windows has no os.makedev and no mount table.
    assert sys.platform != "win32"
    device = os.makedev(0, _PSEUDO_MINOR)
    table = (
        "1 0 8:1 / / rw - ext4 /dev/sda1 rw",
        f"99 1 0:{_PSEUDO_MINOR} / {_mountinfo_path(mount_point)} rw,nosuid - {fs_type} {fs_type} rw",
    )

    def device_of(path: str, result: os.stat_result) -> int:
        on_mount = path == str(mount_point) or path.startswith(str(mount_point) + os.sep)
        return device if on_mount else result.st_dev

    return make_walker(device_of=device_of, mount_table=lambda: table)


@pytest.mark.os_posix
@pytest.mark.parametrize("fs_type", ["proc", "sysfs", "cgroup2", "devpts"])
def test_a_pseudo_filesystem_below_the_root_is_recorded_but_not_descended(tmp_path: Path, fs_type: str) -> None:
    make_files(tmp_path, "rootfs/proc/1/status", "rootfs/etc/hostname")
    rootfs = tmp_path / "rootfs"
    reported: list[str] = []

    walker = _walker_with_a_mount_at(rootfs / "proc", fs_type)
    items = list(walker(root_of(rootfs), plan=WalkPlan(), on_boundary=reported.append))

    records = {item.record.rel_path: item.record for item in items}
    assert records["proc"].kind is EntryKind.DIR
    assert records["proc"].error is None
    assert [name for name in records if name.startswith("proc/")] == []
    assert "etc/hostname" in records
    assert reported == []


@pytest.mark.os_posix
def test_a_pseudo_filesystem_is_not_announced_under_one_file_system(tmp_path: Path) -> None:
    make_files(tmp_path, "proc/1/status", "kept.txt")
    reported: list[str] = []

    walker = _walker_with_a_mount_at(tmp_path / "proc", "proc")
    items = list(walker(root_of(tmp_path), plan=WalkPlan(one_file_system=True), on_boundary=reported.append))

    assert sorted(item.record.rel_path for item in items) == [".", "kept.txt", "proc"]
    assert reported == []


@pytest.mark.os_posix
def test_another_filesystem_type_below_the_root_is_still_descended(tmp_path: Path) -> None:
    make_files(tmp_path, "data/inside.txt")

    walker = _walker_with_a_mount_at(tmp_path / "data", "ext4")
    records = {item.record.rel_path for item in walker(root_of(tmp_path), plan=WalkPlan())}

    assert "data/inside.txt" in records


@pytest.mark.os_posix
def test_a_root_on_a_pseudo_filesystem_is_walked_below_its_own_mount(tmp_path: Path) -> None:
    make_files(tmp_path, "proc/1/status")

    walker = _walker_with_a_mount_at(tmp_path / "proc", "proc")
    records = {item.record.rel_path for item in walker(root_of(tmp_path / "proc"), plan=WalkPlan())}

    assert "1/status" in records


@pytest.mark.os_linux
def test_the_kernel_cgroup_mount_below_a_sys_root_is_recorded_but_not_descended() -> None:
    if not os.path.ismount("/sys/fs/cgroup"):
        pytest.skip("no cgroup filesystem is mounted at /sys/fs/cgroup here")
    records = {item.record.rel_path for item in walk_files(root_of(Path("/sys/fs")), plan=WalkPlan())}

    assert "cgroup" in records
    assert [name for name in records if name.startswith("cgroup/")] == []


@pytest.mark.os_windows
def test_a_junction_below_the_root_is_recorded_not_descended_and_reported(tmp_path: Path) -> None:
    make_files(tmp_path, "elsewhere/inside.txt", "tree/kept.txt")
    tree = tmp_path / "tree"
    make_junction(tree / "joined", tmp_path / "elsewhere")
    reported: list[str] = []

    items = list(walk_files(root_of(tree), plan=WalkPlan(), on_boundary=reported.append))

    records = {item.record.rel_path: item.record for item in items}
    assert records["joined"].kind is EntryKind.DIR
    assert "joined/inside.txt" not in records
    assert reported == [str(tree / "joined")]


@pytest.mark.os_windows
def test_a_directory_symlink_below_the_root_is_a_symlink_row_and_not_reported(tmp_path: Path) -> None:
    make_files(tmp_path, "elsewhere/inside.txt", "tree/kept.txt")
    tree = tmp_path / "tree"
    (tree / "linked").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    reported: list[str] = []

    items = list(walk_files(root_of(tree), plan=WalkPlan(), on_boundary=reported.append))

    records = {item.record.rel_path: item.record for item in items}
    assert records["linked"].kind is EntryKind.SYMLINK
    assert "linked/inside.txt" not in records
    assert reported == []
