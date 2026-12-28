"""The ``.sddiff`` store: pinned schema and the diff rules, on snapshots built with exact records."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import sys
import tracemalloc
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from snapshot_factory import root_info, write_snapshot

from sysdelta.adapters.store.diff import DIFF_APPLICATION_ID, DIFF_SCHEMA_VERSION, diff_snapshots
from sysdelta.adapters.store.snapshot import PARTIAL_SUFFIX
from sysdelta.application.models import DIFF_COLUMNS, DiffRequest
from sysdelta.domain.enums import Capability, DiffCategory, EntryKind, HashAlgorithm, HashState, NoticeCode
from sysdelta.domain.errors import OutputExistsError, RootMismatchError, StoreAccessError, StoreFormatError
from sysdelta.domain.records import FileRecord, SnapshotOptions

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from sysdelta.application.models import DiffResult
    from sysdelta.application.ports import DiffSnapshots
    from sysdelta.domain.records import RootInfo

    # Static conformance: the adapter satisfies the port it implements.
    _assert_diff_snapshots: DiffSnapshots = diff_snapshots

ROOT = "/opt/data"
SHARP_S = "stra" + chr(0xDF) + "e"

PINNED_CHANGES_COLUMNS = (
    ("change_id", "INTEGER", 0, 1),
    ("root", "TEXT", 1, 0),
    ("match_key", "TEXT", 1, 0),
    ("rel_path", "TEXT", 1, 0),
    ("old_rel_path", "TEXT", 0, 0),
    ("path", "TEXT", 1, 0),
    ("category", "TEXT", 1, 0),
    ("noise", "INTEGER", 1, 0),
    ("volatile", "INTEGER", 1, 0),
    ("changed", "TEXT", 1, 0),
    ("old_kind", "TEXT", 0, 0),
    ("new_kind", "TEXT", 0, 0),
    ("old_size", "INTEGER", 0, 0),
    ("new_size", "INTEGER", 0, 0),
    ("old_mtime_ns", "INTEGER", 0, 0),
    ("new_mtime_ns", "INTEGER", 0, 0),
    ("old_hash", "TEXT", 0, 0),
    ("new_hash", "TEXT", 0, 0),
    ("value_name", "TEXT", 0, 0),
    ("old_value_name", "TEXT", 0, 0),
    ("old_type", "TEXT", 0, 0),
    ("new_type", "TEXT", 0, 0),
    ("old_data", "TEXT", 0, 0),
    ("new_data", "TEXT", 0, 0),
)
PINNED_ROOTS_COLUMNS = (
    ("label", "TEXT", 1, 1),
    ("old_os_path", "TEXT", 0, 0),
    ("new_os_path", "TEXT", 0, 0),
    ("case_insensitive", "INTEGER", 1, 0),
    ("not_comparable", "TEXT", 1, 0),
)
PINNED_META_COLUMNS = (("key", "TEXT", 1, 1), ("value", "TEXT", 1, 0))
PINNED_META_KEYS = {
    "format",
    "schema_version",
    "tool_version",
    "created_utc",
    "old_snapshot",
    "new_snapshot",
    "self_paths",
}
SNAPSHOT_REF_KEYS = {"path", "host", "started_utc", "finished_utc", "hash_algorithm", "tool_version"}


def _file(rel_path: str, **fields: Any) -> FileRecord:
    values: dict[str, Any] = {"kind": EntryKind.FILE, "size": 1, "mtime_ns": 10, "atime_ns": 10}
    values.update(fields)
    return FileRecord(rel_path=rel_path, **values)


def _dir(rel_path: str, **fields: Any) -> FileRecord:
    values: dict[str, Any] = {"kind": EntryKind.DIR, "mtime_ns": 10, "atime_ns": 10}
    values.update(fields)
    return FileRecord(rel_path=rel_path, **values)


def _hashed(rel_path: str, digest: str) -> FileRecord:
    return _file(rel_path, hash_state=HashState.HASHED, content_hash=digest)


def _snap(
    path: Path,
    roots: Mapping[RootInfo, Sequence[FileRecord]],
    *,
    hash_algorithm: HashAlgorithm = HashAlgorithm.SHA256,
    self_paths: tuple[str, ...] = (),
    outputs: Mapping[str, str] | None = None,
    options: SnapshotOptions | None = None,
) -> Path:
    return write_snapshot(
        path, roots, hash_algorithm=hash_algorithm, self_paths=self_paths, outputs=outputs, options=options
    )


def _one_root(path: Path, records: Sequence[FileRecord], **kwargs: Any) -> Path:
    return _snap(path, {root_info("data", ROOT): records}, **kwargs)


def _diff(old: Path, new: Path, output: Path, **kwargs: Any) -> DiffResult:
    request = DiffRequest(old=old, new=new, output=output, tool_version="9.9.9", **kwargs)
    return diff_snapshots(request)


def _rows(path: Path, sql: str = "SELECT * FROM changes ORDER BY change_id") -> list[sqlite3.Row]:
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        return list(connection.execute(sql))
    finally:
        connection.close()


def _categories(path: Path) -> dict[str, str]:
    return {row["rel_path"]: row["category"] for row in _rows(path)}


def _pair(tmp_path: Path, old: Sequence[FileRecord], new: Sequence[FileRecord], **kwargs: Any) -> Path:
    output = tmp_path / "out.sddiff"
    _diff(_one_root(tmp_path / "old.sdsnap", old, **kwargs), _one_root(tmp_path / "new.sdsnap", new, **kwargs), output)
    return output


def _table_info(path: Path, table: str) -> tuple[tuple[str, str, int, int], ...]:
    rows = _rows(path, f"PRAGMA table_info({table})")
    return tuple((row["name"], row["type"], row["notnull"], row["pk"]) for row in rows)


@pytest.mark.os_agnostic
def test_a_diff_has_the_pinned_schema(tmp_path: Path) -> None:
    output = _pair(tmp_path, [_file("a")], [_file("a")])

    identity = (_rows(output, "PRAGMA application_id")[0][0], _rows(output, "PRAGMA user_version")[0][0])
    indexes = {row["name"] for row in _rows(output, "SELECT name FROM sqlite_master WHERE type = 'index'")}

    assert identity == (DIFF_APPLICATION_ID, DIFF_SCHEMA_VERSION) == (0x53444431, 4)
    assert _table_info(output, "meta") == PINNED_META_COLUMNS
    assert _table_info(output, "roots") == PINNED_ROOTS_COLUMNS
    assert _table_info(output, "changes") == PINNED_CHANGES_COLUMNS
    assert indexes == {"changes_category", "changes_match_key"}
    assert [row["unique"] for row in _rows(output, "PRAGMA index_list(changes)")] == [0, 0]


@pytest.mark.os_agnostic
def test_the_pinned_diff_columns_are_columns_of_the_changes_table(tmp_path: Path) -> None:
    output = _pair(tmp_path, [_file("a")], [_file("a")])

    columns = {name for name, _type, _notnull, _pk in _table_info(output, "changes")}

    assert set(DIFF_COLUMNS) <= columns
    assert len(set(DIFF_COLUMNS)) == len(DIFF_COLUMNS) == 22


@pytest.mark.os_agnostic
def test_diff_meta_holds_exactly_the_pinned_keys(tmp_path: Path) -> None:
    old = _one_root(tmp_path / "old.sdsnap", [_file("a")], self_paths=("/opt/x.sdsnap", "/opt/b.sdsnap"))
    new = _one_root(tmp_path / "new.sdsnap", [_file("a")], self_paths=("/opt/b.sdsnap", "/opt/a.sdsnap"))
    output = tmp_path / "out.sddiff"
    _diff(old, new, output)

    meta = {row["key"]: row["value"] for row in _rows(output, "SELECT key, value FROM meta")}
    old_ref = json.loads(meta["old_snapshot"])

    assert set(meta) == PINNED_META_KEYS
    assert (meta["format"], meta["schema_version"], meta["tool_version"]) == ("sddiff", "4", "9.9.9")
    assert meta["created_utc"].endswith("Z")
    assert len(meta["created_utc"]) == len("2026-01-01T00:00:00.000000Z")
    assert set(old_ref) == SNAPSHOT_REF_KEYS == set(json.loads(meta["new_snapshot"]))
    assert old_ref["path"] == str(old)
    assert (old_ref["host"], old_ref["hash_algorithm"], old_ref["tool_version"]) == ("example-host", "sha256", "0.0.0")
    assert json.loads(meta["self_paths"]) == ["/opt/a.sdsnap", "/opt/b.sdsnap", "/opt/x.sdsnap"]


@pytest.mark.os_agnostic
def test_each_category_is_produced_by_its_own_change(tmp_path: Path) -> None:
    old = [
        _file("deleted"),
        _hashed("modified", "aa"),
        _hashed("silent", "aa"),
        _file("metadata"),
        _file("typechange"),
        _file("unchanged"),
    ]
    new = [
        _file("added"),
        _file("modified", size=2, mtime_ns=20, hash_state=HashState.HASHED, content_hash="bb"),
        _hashed("silent", "bb"),
        _file("metadata", mtime_ns=20),
        _dir("typechange"),
        _file("unchanged"),
    ]

    output = _pair(tmp_path, old, new)

    assert _categories(output) == {
        "added": "added",
        "deleted": "deleted",
        "modified": "modified",
        "silent": "silent",
        "metadata": "metadata",
        "typechange": "type_changed",
    }


@pytest.mark.os_agnostic
def test_changed_lists_the_sorted_field_names(tmp_path: Path) -> None:
    new = _file("a", size=2, mtime_ns=20, atime_ns=30, hash_state=HashState.HASHED, content_hash="bb")
    output = _pair(tmp_path, [_hashed("a", "aa")], [new])

    (row,) = _rows(output)

    assert json.loads(row["changed"]) == ["atime_ns", "content_hash", "mtime_ns", "size"]
    assert (row["noise"], row["volatile"]) == (0, 0)


@pytest.mark.os_agnostic
def test_a_row_carries_both_sides_and_the_display_path(tmp_path: Path) -> None:
    new = _file("sub/a", size=2, mtime_ns=20, hash_state=HashState.HASHED, content_hash="bb")
    output = _pair(tmp_path, [_file("sub/a", hash_state=HashState.HASHED, content_hash="aa")], [new])

    (row,) = _rows(output)

    assert (row["root"], row["match_key"], row["rel_path"], row["path"]) == ("data", "sub/a", "sub/a", ROOT + "/sub/a")
    assert (row["old_kind"], row["new_kind"], row["old_size"], row["new_size"]) == ("file", "file", 1, 2)
    assert (row["old_mtime_ns"], row["new_mtime_ns"], row["old_hash"], row["new_hash"]) == (10, 20, "aa", "bb")


@pytest.mark.os_agnostic
def test_rows_are_ordered_by_root_then_key(tmp_path: Path) -> None:
    roots_old = {root_info("zeta", "/opt/z"): [_file("b"), _file("a")], root_info("alpha", "/opt/a"): [_file("y")]}
    roots_new = {root_info("alpha", "/opt/a"): [_file("x")], root_info("zeta", "/opt/z"): [_file("c")]}
    output = tmp_path / "out.sddiff"
    _diff(_snap(tmp_path / "old.sdsnap", roots_old), _snap(tmp_path / "new.sdsnap", roots_new), output)

    order = [(row["root"], row["match_key"]) for row in _rows(output)]

    assert order == [("alpha", "x"), ("alpha", "y"), ("zeta", "a"), ("zeta", "b"), ("zeta", "c")]
    assert [row["change_id"] for row in _rows(output)] == sorted(row["change_id"] for row in _rows(output))


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("case_insensitive", "expected"),
    [
        (True, {"dir": "metadata", "dir/file.txt": "metadata"}),
        (False, {"Dir": "deleted", "Dir/File.txt": "deleted", "dir": "added", "dir/file.txt": "added"}),
    ],
    ids=["insensitive", "sensitive-control"],
)
def test_a_case_insensitive_root_pairs_names_that_differ_in_case(
    tmp_path: Path, case_insensitive: bool, expected: dict[str, str]
) -> None:
    info = root_info("data", ROOT, case_insensitive=case_insensitive)
    old = _snap(tmp_path / "old.sdsnap", {info: [_dir("Dir"), _file("Dir/File.txt")]})
    new = _snap(tmp_path / "new.sdsnap", {info: [_dir("dir"), _file("dir/file.txt")]})
    output = tmp_path / "out.sddiff"

    _diff(old, new, output)

    assert _categories(output) == expected


@pytest.mark.os_agnostic
def test_colliding_names_diff_without_a_key_clash(tmp_path: Path) -> None:
    info = root_info("data", ROOT, case_insensitive=True)
    old = _snap(
        tmp_path / "old.sdsnap", {info: [_file("strasse", size=1, mtime_ns=10), _file(SHARP_S, size=2, mtime_ns=20)]}
    )
    new = _snap(tmp_path / "new.sdsnap", {info: [_file(SHARP_S, size=3, mtime_ns=30)]})
    output = tmp_path / "out.sddiff"

    _diff(old, new, output)
    rows = [(r["match_key"], r["rel_path"], r["category"], r["old_size"], r["new_size"]) for r in _rows(output)]

    assert rows == [
        ("strasse", SHARP_S, "modified", 2, 3),
        ("strasse", "strasse", "deleted", 1, None),
    ]


def _renames(path: Path) -> list[tuple[str, str | None, str, list[str]]]:
    return [(r["rel_path"], r["old_rel_path"], r["category"], json.loads(r["changed"])) for r in _rows(path)]


@pytest.mark.os_agnostic
def test_a_renamed_folder_is_one_row_that_names_its_old_path(tmp_path: Path) -> None:
    """What lies below it moved with it; only an entry that changed itself has a row, with its old path."""
    info = root_info("data", ROOT, case_insensitive=True)
    below = [_dir("{0}/sub"), _file("{0}/sub/same.txt"), _file("{0}/sub/grown.txt")]
    old = [_dir("Dir"), *(replace(record, rel_path=record.rel_path.format("Dir")) for record in below)]
    new = [_dir("dir"), *(replace(record, rel_path=record.rel_path.format("dir")) for record in below)]
    new[-1] = replace(new[-1], size=2, mtime_ns=20)
    output = tmp_path / "out.sddiff"

    _diff(_snap(tmp_path / "old.sdsnap", {info: old}), _snap(tmp_path / "new.sdsnap", {info: new}), output)

    assert _renames(output) == [
        ("dir", "Dir", "metadata", ["name"]),
        ("dir/sub/grown.txt", "Dir/sub/grown.txt", "modified", ["mtime_ns", "size"]),
    ]


@pytest.mark.os_agnostic
def test_a_replaced_file_below_a_renamed_folder_is_silent_unless_renamed_itself(tmp_path: Path) -> None:
    """A replaced file that kept its name and mtime is silent, whatever case the folder above it changed to."""
    info = root_info("data", ROOT, case_insensitive=True, capabilities=frozenset({Capability.FILE_ID}))
    old = [
        _dir("D", file_id="1"),
        replace(_hashed("D/x", "aa"), file_id="2"),
        replace(_hashed("D/y", "aa"), file_id="3"),
    ]
    new = [
        _dir("d", file_id="1"),
        replace(_hashed("d/x", "bb"), file_id="4"),
        replace(_hashed("d/Y", "bb"), file_id="5"),
    ]
    output = tmp_path / "out.sddiff"

    _diff(_snap(tmp_path / "old.sdsnap", {info: old}), _snap(tmp_path / "new.sdsnap", {info: new}), output)

    assert _renames(output) == [
        ("d", "D", "metadata", ["name"]),
        ("d/x", "D/x", "silent", ["content_hash", "file_id"]),
        ("d/Y", "D/y", "modified", ["content_hash", "file_id", "name"]),
    ]


_RAW_FOLDER = b"dir\xff"


def _replaced(path: str, *, file_id: str | None = "new") -> FileRecord:
    """The file at *path* in the second snapshot: other content, the time it had before, another file."""
    return replace(_hashed(path, "bb"), file_id=file_id)


def _before(path: str, *, file_id: str | None = "old") -> FileRecord:
    return replace(_hashed(path, "aa"), file_id=file_id)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("old", "new", "row"),
    [
        pytest.param(
            [_dir("D", file_id="1"), _dir("d", file_id="2"), _before("D/x")],
            [_dir("D", file_id="1"), _dir("d", file_id="2"), _replaced("d/x")],
            ("d/x", "D/x", "modified"),
            id="twin-folders",
        ),
        pytest.param(
            [_dir("D", file_id="1"), _before("D/x")],
            [_dir("d", file_id="1"), _replaced("d/x")],
            ("d/x", "D/x", "silent"),
            id="renamed-folder",
        ),
        pytest.param(
            [_dir("D", file_id="1"), _before("D/x")],
            [_dir("D", file_id="1"), _dir("d", file_id="2"), _replaced("d/x")],
            ("d/x", "D/x", "modified"),
            id="folder-that-stayed",
        ),
        pytest.param(
            [_dir("D", file_id="1"), _dir("D/S", file_id="2"), _before("D/S/x")],
            [_dir("d", file_id="1"), _dir("d/s", file_id="2"), _replaced("d/s/x")],
            ("d/s/x", "D/S/x", "silent"),
            id="both-levels-renamed",
        ),
        pytest.param(
            [_dir("D", file_id="1"), _dir("D/s", file_id="2"), _before("D/s/x")],
            [_dir("d", file_id="1"), _dir("d/s", file_id="2"), _replaced("d/s/x")],
            ("d/s/x", "D/s/x", "silent"),
            id="upper-level-renamed",
        ),
        pytest.param(
            [
                _dir("D", file_id="1"),
                _dir("D/S", file_id="2"),
                _dir("D/s", file_id="3"),
                _before("D/S/x"),
            ],
            [
                _dir("d", file_id="1"),
                _dir("d/S", file_id="2"),
                _dir("d/s", file_id="3"),
                _replaced("d/s/x"),
            ],
            ("d/s/x", "D/S/x", "modified"),
            id="twins-below-a-renamed-folder",
        ),
        pytest.param(
            [
                _dir("D", file_id="1"),
                _dir("d", file_id="2"),
                _dir("D/S", file_id="3"),
                _before("D/S/x"),
            ],
            [
                _dir("D", file_id="1"),
                _dir("d", file_id="2"),
                _dir("d/s", file_id="4"),
                _replaced("d/s/x"),
            ],
            ("d/s/x", "D/S/x", "modified"),
            id="renamed-folder-below-twins",
        ),
        pytest.param(
            [_dir("D", file_id="1"), _dir("D-", file_id="3"), _before("D/x")],
            [_dir("d", file_id="1"), _dir("d-", file_id="3"), _replaced("d/x")],
            ("d/x", "D/x", "silent"),
            id="another-renamed-folder-sorts-between",
        ),
        pytest.param(
            [_dir("D", file_id="1"), _dir("d", file_id="2"), _before("D/x")],
            [_dir("D", file_id="1"), _dir("d", file_id="2"), _replaced("d/x", file_id=None)],
            ("d/x", "D/x", "silent"),
            id="twin-folders-without-a-file-id",
        ),
        pytest.param(
            [_dir("D", file_id="1"), _before("D/x")],
            [_dir("d", file_id="2"), _replaced("d/x")],
            ("d/x", "D/x", "modified"),
            id="folder-replaced",
        ),
        pytest.param(
            [_dir("D", file_id="1"), _before("D/x")],
            [_dir("d"), _replaced("d/x")],
            ("d/x", "D/x", "silent"),
            id="new-folder-id-unknown",
        ),
        pytest.param(
            [_dir("D"), _before("D/x")],
            [_dir("d", file_id="2"), _replaced("d/x")],
            ("d/x", "D/x", "silent"),
            id="old-folder-id-unknown",
        ),
        pytest.param(
            [_dir("D"), _before("D/x")],
            [_dir("d"), _replaced("d/x")],
            ("d/x", "D/x", "silent"),
            id="folder-ids-unknown",
        ),
        pytest.param(
            [_dir("D", file_id="1"), _dir("D/S", file_id="2"), _before("D/S/x")],
            [_dir("d", file_id="1"), _dir("d/s", file_id="3"), _replaced("d/s/x")],
            ("d/s/x", "D/S/x", "modified"),
            id="replaced-below-renamed",
        ),
        pytest.param(
            [_dir("D", file_id="1"), _dir("D/S", file_id="2"), _before("D/S/x")],
            [_dir("d", file_id="3"), _dir("d/s", file_id="2"), _replaced("d/s/x")],
            ("d/s/x", "D/S/x", "modified"),
            id="renamed-below-replaced",
        ),
        pytest.param(
            [_dir("D", file_id="1"), _before("D/x")],
            [_dir("D", file_id="1"), _replaced("D/x")],
            ("D/x", None, "silent"),
            id="same-path",
        ),
    ],
)
def test_a_replaced_file_is_silent_only_where_its_folder_is_the_same(
    tmp_path: Path, old: Sequence[FileRecord], new: Sequence[FileRecord], row: tuple[str, str | None, str]
) -> None:
    """A folder in another case is the same folder when it is paired with it and the file ids allow it."""
    info = root_info("data", ROOT, case_insensitive=True, capabilities=frozenset({Capability.FILE_ID}))
    output = tmp_path / "out.sddiff"

    _diff(_snap(tmp_path / "old.sdsnap", {info: old}), _snap(tmp_path / "new.sdsnap", {info: new}), output)

    (found,) = [change for change in _renames(output) if change[0] == row[0]]
    assert found[:3] == row


@pytest.mark.os_agnostic
def test_a_replaced_folder_keeps_its_own_row_with_the_old_name(tmp_path: Path) -> None:
    """Only what lies below it is judged by its file id; the folder is still paired by its name."""
    info = root_info("data", ROOT, case_insensitive=True, capabilities=frozenset({Capability.FILE_ID}))
    old = _snap(tmp_path / "old.sdsnap", {info: [_dir("D", file_id="1"), _before("D/x"), _before("D/y", file_id="7")]})
    new = _snap(
        tmp_path / "new.sdsnap", {info: [_dir("d", file_id="2"), _replaced("d/x"), _replaced("d/y", file_id="7")]}
    )
    output = tmp_path / "out.sddiff"

    _diff(old, new, output)

    assert _renames(output) == [
        ("d", "D", "metadata", ["file_id", "name"]),
        ("d/x", "D/x", "modified", ["content_hash", "file_id"]),
        ("d/y", "D/y", "silent", ["content_hash"]),
    ]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("twins", "category"), [(False, "silent"), (True, "modified")])
def test_a_folder_name_that_is_not_text_is_followed_too(tmp_path: Path, *, twins: bool, category: str) -> None:
    def raw(record: FileRecord, name: bytes) -> FileRecord:
        text = name.decode("utf-8", "backslashreplace").replace("\\xff", "\\udcff")
        return replace(record, rel_path=text, name_key=name.hex())

    upper, lower = _RAW_FOLDER.upper(), _RAW_FOLDER
    info = root_info("data", ROOT, case_insensitive=True, capabilities=frozenset({Capability.FILE_ID}))
    folders = [raw(_dir("", file_id="1"), upper), raw(_dir("", file_id="2" if twins else "1"), lower)]
    old = [*(folders if twins else folders[:1]), raw(_before(""), upper + b"/x")]
    new = [*(folders if twins else folders[1:]), raw(_replaced(""), lower + b"/x")]
    output = tmp_path / "out.sddiff"

    _diff(_snap(tmp_path / "old.sdsnap", {info: old}), _snap(tmp_path / "new.sdsnap", {info: new}), output)

    assert _categories(output)["dir\\udcff/x"] == category


@pytest.mark.os_agnostic
def test_a_rename_with_the_windows_fields_recorded_is_one_row(tmp_path: Path) -> None:
    info = root_info("data", ROOT, case_insensitive=True, capabilities=frozenset(Capability))
    windows = {"win_attributes": 0x20, "birth_ns": 5, "ctime_ns": 10, "file_id": "7", "nlink": 1}
    old = [_dir("Dir", file_id="6"), _file("Dir/a.exe", **windows), _file("B.exe", **windows)]
    new = [_dir("dir", file_id="6"), _file("dir/a.exe", **windows), _file("b.exe", **windows)]
    output = tmp_path / "out.sddiff"

    _diff(_snap(tmp_path / "old.sdsnap", {info: old}), _snap(tmp_path / "new.sdsnap", {info: new}), output)

    assert _renames(output) == [("b.exe", "B.exe", "metadata", ["name"]), ("dir", "Dir", "metadata", ["name"])]


@pytest.mark.os_agnostic
def test_a_row_without_a_rename_has_no_old_path(tmp_path: Path) -> None:
    output = _pair(tmp_path, [_file("gone"), _file("grown")], [_file("grown", size=2), _file("made")])

    assert [(row["rel_path"], row["old_rel_path"]) for row in _rows(output)] == [
        ("gone", None),
        ("grown", None),
        ("made", None),
    ]


def _case_variants(count: int) -> list[str]:
    """*count* names that differ only in case, so all of them share one folded path."""
    letters = "abcdefghijklmnop"
    return [
        "".join(char.upper() if number >> bit & 1 else char for bit, char in enumerate(letters))
        for number in range(count)
    ]


def _diff_peak(directory: Path, before: Sequence[FileRecord], after: Sequence[FileRecord], *, changes: int) -> int:
    """The peak traced memory of a diff of the two sides, which gives *changes* rows."""
    directory.mkdir()
    info = root_info("data", ROOT, case_insensitive=True)
    old = _snap(directory / "old.sdsnap", {info: before})
    new = _snap(directory / "new.sdsnap", {info: after})
    output = directory / "out.sddiff"
    _diff(old, new, directory / "warm.sddiff")
    tracemalloc.start()
    try:
        result = _diff(old, new, output)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert result.changes == changes
    return peak


@pytest.mark.os_agnostic
def test_a_diff_holds_no_more_for_a_large_group_of_case_variants(tmp_path: Path) -> None:
    """One folded path shared by every entry of both sides is streamed like any other entries."""

    def peak(directory: Path, count: int) -> int:
        files = [_file(name) for name in _case_variants(2 * count)]
        return _diff_peak(directory, files[:count], files[count:], changes=2 * count)

    small, large = peak(tmp_path / "small", 2_000), peak(tmp_path / "large", 16_000)
    assert large - small <= 64 * 1024


@pytest.mark.os_agnostic
def test_a_diff_holds_no_more_for_many_renamed_folders(tmp_path: Path) -> None:
    """A renamed folder is remembered only while rows below it can come."""

    def side(letter: str, count: int) -> list[FileRecord]:
        names = [f"{letter}{index:06}" for index in range(count)]
        return [record for name in names for record in (_dir(name), _file(f"{name}/x"))]

    def peak(directory: Path, count: int) -> int:
        return _diff_peak(directory, side("D", count), side("d", count), changes=count)

    small, large = peak(tmp_path / "small", 2_000), peak(tmp_path / "large", 16_000)
    assert large - small <= 64 * 1024, (small, large)


@pytest.mark.os_agnostic
def test_a_capability_on_one_side_only_is_not_comparable_and_never_a_change(tmp_path: Path) -> None:
    old = _snap(
        tmp_path / "old.sdsnap",
        {root_info("data", ROOT, capabilities=frozenset({Capability.MODE})): [_file("a", mode=0o644)]},
    )
    new = _snap(tmp_path / "new.sdsnap", {root_info("data", ROOT): [_file("a", mode=0o600)]})
    output = tmp_path / "out.sddiff"

    result = _diff(old, new, output)
    (root_row,) = _rows(output, "SELECT * FROM roots")

    assert _rows(output) == []
    assert "mode" in json.loads(root_row["not_comparable"])
    assert result.roots[0].not_comparable == ("mode",)


@pytest.mark.os_agnostic
def test_a_capability_on_both_sides_is_compared(tmp_path: Path) -> None:
    info = root_info("data", ROOT, capabilities=frozenset({Capability.MODE}))
    old = _snap(tmp_path / "old.sdsnap", {info: [_file("a", mode=0o644)]})
    new = _snap(tmp_path / "new.sdsnap", {info: [_file("a", mode=0o600)]})
    output = tmp_path / "out.sddiff"

    _diff(old, new, output)

    assert [json.loads(row["changed"]) for row in _rows(output)] == [["mode"]]


@pytest.mark.os_agnostic
def test_different_hash_algorithms_make_hashes_not_comparable(tmp_path: Path) -> None:
    old = _one_root(tmp_path / "old.sdsnap", [_hashed("a", "aa")], hash_algorithm=HashAlgorithm.SHA256)
    new = _one_root(tmp_path / "new.sdsnap", [_hashed("a", "bb")], hash_algorithm=HashAlgorithm.XXH3)
    output = tmp_path / "out.sddiff"

    _diff(old, new, output)
    (root_row,) = _rows(output, "SELECT * FROM roots")

    assert _rows(output) == []
    assert json.loads(root_row["not_comparable"]) == ["content_hash"]


@pytest.mark.os_agnostic
def test_no_hash_on_both_sides_makes_hashes_not_comparable(tmp_path: Path) -> None:
    output = _pair(tmp_path, [_file("a")], [_file("a")], hash_algorithm=HashAlgorithm.NONE)

    (root_row,) = _rows(output, "SELECT * FROM roots")

    assert json.loads(root_row["not_comparable"]) == ["content_hash"]


@pytest.mark.os_agnostic
def test_not_comparable_lists_capabilities_sorted_then_content_hash(tmp_path: Path) -> None:
    capabilities = frozenset({Capability.MODE, Capability.ACL, Capability.NLINK})
    old = _snap(tmp_path / "old.sdsnap", {root_info("data", ROOT, capabilities=capabilities): [_file("a")]})
    new_info = root_info("data", ROOT, capabilities=frozenset({Capability.NLINK}))
    new = _snap(tmp_path / "new.sdsnap", {new_info: [_file("a")]}, hash_algorithm=HashAlgorithm.BLAKE3)
    output = tmp_path / "out.sddiff"

    _diff(old, new, output)
    (root_row,) = _rows(output, "SELECT * FROM roots")

    assert json.loads(root_row["not_comparable"]) == ["acl", "mode", "content_hash"]


@pytest.mark.os_agnostic
def test_an_unpaired_root_reports_all_its_entries_and_warns(tmp_path: Path) -> None:
    roots_old = {root_info("data", ROOT): [_file("a")], root_info("gone", "/opt/gone"): [_dir("."), _file("g")]}
    roots_new = {root_info("data", ROOT): [_file("a")], root_info("fresh", "/opt/fresh"): [_file("f")]}
    output = tmp_path / "out.sddiff"

    result = _diff(_snap(tmp_path / "old.sdsnap", roots_old), _snap(tmp_path / "new.sdsnap", roots_new), output)
    roots = {row["label"]: row for row in _rows(output, "SELECT * FROM roots")}

    assert [(row["root"], row["rel_path"], row["category"]) for row in _rows(output)] == [
        ("fresh", "f", "added"),
        ("gone", ".", "deleted"),
        ("gone", "g", "deleted"),
    ]
    assert (roots["gone"]["old_os_path"], roots["gone"]["new_os_path"]) == ("/opt/gone", None)
    assert (roots["fresh"]["old_os_path"], roots["fresh"]["new_os_path"]) == (None, "/opt/fresh")
    assert json.loads(roots["gone"]["not_comparable"]) == []
    assert [notice.message for notice in result.notices] == [
        "root fresh exists only in the new snapshot; all its entries are reported as added",
        "root gone exists only in the old snapshot; all its entries are reported as deleted",
    ]
    assert [(summary.label, summary.paired) for summary in result.roots] == [
        ("data", True),
        ("fresh", False),
        ("gone", False),
    ]


@pytest.mark.os_agnostic
def test_a_root_captured_with_two_case_settings_is_refused(tmp_path: Path) -> None:
    old = _snap(tmp_path / "old.sdsnap", {root_info("data", ROOT, case_insensitive=True): [_file("a")]})
    new = _snap(tmp_path / "new.sdsnap", {root_info("data", ROOT, case_insensitive=False): [_file("a")]})
    output = tmp_path / "out.sddiff"

    with pytest.raises(RootMismatchError) as caught:
        _diff(old, new, output)

    assert "data" in str(caught.value)
    assert "--ignore-case" in str(caught.value)
    assert "--no-ignore-case" in str(caught.value)
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["new.sdsnap", "old.sdsnap"]


@pytest.mark.os_agnostic
def test_the_earlier_snapshot_file_is_self(tmp_path: Path) -> None:
    old = _one_root(tmp_path / "old.sdsnap", [_dir("."), _file("a")], outputs={"data": "before.sdsnap"})
    new = _one_root(tmp_path / "new.sdsnap", [_dir("."), _file("a"), _file("before.sdsnap")])
    output = tmp_path / "out.sddiff"

    _diff(old, new, output)

    assert _categories(output) == {"before.sdsnap": "self"}


@pytest.mark.os_agnostic
def test_the_parent_directory_of_a_self_path_is_self_when_only_times_changed(tmp_path: Path) -> None:
    old = _one_root(tmp_path / "old.sdsnap", [_dir("sub")], outputs={"data": "sub/before.sdsnap"})
    new = _one_root(tmp_path / "new.sdsnap", [_dir("sub", mtime_ns=20, atime_ns=20), _file("sub/before.sdsnap")])
    output = tmp_path / "out.sddiff"

    _diff(old, new, output)
    rows = {row["rel_path"]: (row["category"], json.loads(row["changed"])) for row in _rows(output)}

    assert rows == {"sub": ("self", ["atime_ns", "mtime_ns"]), "sub/before.sdsnap": ("self", [])}


@pytest.mark.os_agnostic
def test_a_real_file_added_beside_the_snapshot_is_still_added(tmp_path: Path) -> None:
    old = _one_root(tmp_path / "old.sdsnap", [_dir(".")], outputs={"data": "before.sdsnap"})
    new = _one_root(tmp_path / "new.sdsnap", [_dir(".", mtime_ns=20), _file("before.sdsnap"), _file("real.txt")])
    output = tmp_path / "out.sddiff"

    _diff(old, new, output)

    assert _categories(output) == {".": "self", "before.sdsnap": "self", "real.txt": "added"}


@pytest.mark.os_agnostic
@pytest.mark.parametrize("case_insensitive", [False, True])
def test_an_own_entry_counts_in_its_own_root_and_by_its_exact_name(tmp_path: Path, *, case_insensitive: bool) -> None:
    holder = root_info("holder", "/opt/a", case_insensitive=case_insensitive)
    other = root_info("other", "/opt/b", case_insensitive=case_insensitive)
    files = [_file("OUT.sdsnap"), _file("out.sdsnap")]
    old = _snap(tmp_path / "old.sdsnap", {holder: [], other: []}, outputs={"holder": "out.sdsnap"})
    new = _snap(tmp_path / "new.sdsnap", {holder: files, other: files})
    output = tmp_path / "out.sddiff"

    _diff(old, new, output)

    assert {(row["root"], row["rel_path"]): row["category"] for row in _rows(output)} == {
        ("holder", "out.sdsnap"): "self",
        ("holder", "OUT.sdsnap"): "added",
        ("other", "out.sdsnap"): "added",
        ("other", "OUT.sdsnap"): "added",
    }


@pytest.mark.os_agnostic
@pytest.mark.parametrize("case_insensitive", [False, True])
def test_a_file_at_an_output_path_a_snapshot_stored_is_self(tmp_path: Path, *, case_insensitive: bool) -> None:
    info = root_info("data", ROOT, case_insensitive=case_insensitive)
    old = _snap(tmp_path / "old.sdsnap", {info: []}, self_paths=(ROOT + "/before.sdsnap",))
    new = _snap(tmp_path / "new.sdsnap", {info: [_file("BEFORE.sdsnap"), _file("before.sdsnap")]})
    output = tmp_path / "out.sddiff"

    _diff(old, new, output)

    assert _categories(output) == {"before.sdsnap": "self", "BEFORE.sdsnap": "added"}


@pytest.mark.os_agnostic
def test_a_user_file_never_becomes_the_new_name_of_an_output_known_by_its_path(tmp_path: Path) -> None:
    info = root_info("data", ROOT, case_insensitive=True)
    old = _snap(tmp_path / "old.sdsnap", {info: [_file("out.sdsnap")]}, self_paths=(ROOT + "/out.sdsnap",))
    new = _snap(tmp_path / "new.sdsnap", {info: [_file("OUT.sdsnap")]})
    output = tmp_path / "out.sddiff"

    _diff(old, new, output)

    assert _categories(output) == {"out.sdsnap": "self", "OUT.sdsnap": "added"}


@pytest.mark.os_agnostic
def test_a_label_that_names_two_folders_knows_the_output_in_the_folder_it_lies_in(tmp_path: Path) -> None:
    before, after = root_info("data", "/opt/before"), root_info("data", "/opt/after")
    old = _snap(tmp_path / "old.sdsnap", {before: [_file("b")]}, self_paths=("/opt/after/a", "/opt/after/b"))
    new = _snap(tmp_path / "new.sdsnap", {after: [_file("a")]})
    output = tmp_path / "out.sddiff"

    _diff(old, new, output)

    assert _categories(output) == {"a": "self", "b": "deleted"}


@pytest.mark.os_agnostic
def test_a_stored_output_path_is_split_the_way_its_root_is_written(tmp_path: Path) -> None:
    info = root_info("data", "C:\\data", case_insensitive=True)
    old = _snap(tmp_path / "old.sdsnap", {info: []}, self_paths=("C:\\data\\out\\run.sdsnap",))
    new = _snap(tmp_path / "new.sdsnap", {info: [_file("out/run.sdsnap")]})
    output = tmp_path / "out.sddiff"

    _diff(old, new, output)

    assert _categories(output) == {"out/run.sdsnap": "self"}


@pytest.mark.os_agnostic
@pytest.mark.parametrize("root", ["/opt/d\\udcff", "/opt"])
def test_a_stored_output_path_that_can_mean_two_files_makes_neither_self(tmp_path: Path, root: str) -> None:
    rel_path = "/opt/d\\udcff/run.sdsnap".removeprefix(root + "/")
    info = root_info("data", root)
    old = _snap(tmp_path / "old.sdsnap", {info: []}, self_paths=("/opt/d\\udcff/run.sdsnap",))
    new = _snap(tmp_path / "new.sdsnap", {info: [_file(rel_path)]})
    output = tmp_path / "out.sddiff"

    _diff(old, new, output)

    assert _categories(output) == {rel_path: "added"}


@pytest.mark.os_agnostic
def test_volatile_is_flagged_for_a_cache_path(tmp_path: Path) -> None:
    output = _pair(tmp_path, [], [_file("sub/.cache/x")])

    (row,) = _rows(output)

    assert (row["category"], row["volatile"]) == ("added", 1)


@pytest.mark.os_agnostic
def test_a_plain_path_is_not_volatile(tmp_path: Path) -> None:
    output = _pair(tmp_path, [], [_file("sub/cached/x")])

    (row,) = _rows(output)

    assert (row["category"], row["volatile"]) == ("added", 0)


@pytest.mark.os_agnostic
def test_an_atime_only_change_is_stored_as_noise(tmp_path: Path) -> None:
    output = _pair(tmp_path, [_file("a")], [_file("a", atime_ns=99)])

    (row,) = _rows(output)

    assert (row["category"], row["noise"], json.loads(row["changed"])) == ("metadata", 1, ["atime_ns"])


@pytest.mark.os_agnostic
def test_the_tally_counts_rows_per_category_noise_and_volatile(tmp_path: Path) -> None:
    old = [_file("a"), _file("b")]
    new = [_file("a", atime_ns=99), _file("b", atime_ns=99), _file("c"), _file("x/.cache/y")]

    output = tmp_path / "out.sddiff"
    result = _diff(_one_root(tmp_path / "old.sdsnap", old), _one_root(tmp_path / "new.sdsnap", new), output)

    assert dict(result.tally) == {
        (DiffCategory.METADATA, True, False): 2,
        (DiffCategory.ADDED, False, False): 1,
        (DiffCategory.ADDED, False, True): 1,
    }
    assert result.changes == len(_rows(output)) == 4
    assert result.output == output


@pytest.mark.os_agnostic
def test_rows_are_written_in_batches_of_any_size(tmp_path: Path) -> None:
    old = [_file(f"f{index:03d}") for index in range(25)]
    new = [_file(f"f{index:03d}", size=2) for index in range(25)]
    old_path = _one_root(tmp_path / "old.sdsnap", old)
    new_path = _one_root(tmp_path / "new.sdsnap", new)

    small = _diff(old_path, new_path, tmp_path / "small.sddiff", batch_rows=1)
    large = _diff(old_path, new_path, tmp_path / "large.sddiff", batch_rows=1000)

    assert small.changes == large.changes == 25
    assert [row["rel_path"] for row in _rows(tmp_path / "small.sddiff")] == [f"f{index:03d}" for index in range(25)]


def _fingerprint(path: Path) -> tuple[str, int]:
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns


@pytest.mark.os_agnostic
def test_the_inputs_are_not_modified(tmp_path: Path) -> None:
    old = _one_root(tmp_path / "old.sdsnap", [_file("a"), _file("b")])
    new = _one_root(tmp_path / "new.sdsnap", [_file("a", size=5), _file("c")])
    before = (_fingerprint(old), _fingerprint(new))

    _diff(old, new, tmp_path / "out.sddiff")

    assert (_fingerprint(old), _fingerprint(new)) == before


@pytest.mark.os_agnostic
def test_a_diff_file_is_refused_as_an_input(tmp_path: Path) -> None:
    output = _pair(tmp_path, [_file("a")], [_file("a")])
    new = tmp_path / "new.sdsnap"

    with pytest.raises(StoreFormatError, match="not a sysdelta snapshot"):
        _diff(output, new, tmp_path / "again.sddiff")


@pytest.mark.os_agnostic
def test_a_file_that_is_not_a_database_is_refused_as_an_input(tmp_path: Path) -> None:
    bogus = tmp_path / "bogus.sdsnap"
    bogus.write_bytes(b"this is not a database at all, just text" * 100)
    new = _one_root(tmp_path / "new.sdsnap", [_file("a")])

    with pytest.raises(StoreFormatError, match="not a SQLite database"):
        _diff(bogus, new, tmp_path / "out.sddiff")

    assert not (tmp_path / "out.sddiff").exists()


@pytest.mark.os_agnostic
def test_an_existing_output_is_refused_without_force(tmp_path: Path) -> None:
    output = _pair(tmp_path, [_file("a")], [_file("a", size=3)])
    old, new = tmp_path / "old.sdsnap", tmp_path / "new.sdsnap"
    content = output.read_bytes()

    with pytest.raises(OutputExistsError, match="--force"):
        _diff(old, new, output)

    assert output.read_bytes() == content


@pytest.mark.os_agnostic
def test_an_existing_output_is_replaced_with_force(tmp_path: Path) -> None:
    output = tmp_path / "out.sddiff"
    output.write_text("old content", encoding="utf-8")
    old = _one_root(tmp_path / "old.sdsnap", [_file("a")])
    new = _one_root(tmp_path / "new.sdsnap", [_file("a", size=3)])

    result = _diff(old, new, output, force=True)

    assert result.changes == len(_rows(output)) == 1


@pytest.mark.os_agnostic
def test_an_output_that_is_a_directory_is_refused_even_with_force(tmp_path: Path) -> None:
    old = _one_root(tmp_path / "old.sdsnap", [_file("a")])
    new = _one_root(tmp_path / "new.sdsnap", [_file("a")])
    output = tmp_path / "out.sddiff"
    output.mkdir()

    with pytest.raises(StoreAccessError, match="is a directory"):
        _diff(old, new, output, force=True)


@pytest.mark.os_posix
def test_an_output_that_is_not_a_regular_file_is_refused_even_with_force(tmp_path: Path) -> None:
    old = _one_root(tmp_path / "old.sdsnap", [_file("a")])
    new = _one_root(tmp_path / "new.sdsnap", [_file("a")])
    output = tmp_path / "out.sddiff"
    if sys.platform != "win32":
        os.mkfifo(output)

    with pytest.raises(StoreAccessError, match="not a regular file"):
        _diff(old, new, output, force=True)

    assert stat.S_ISFIFO(output.stat().st_mode)


@pytest.mark.os_agnostic
def test_an_output_that_is_an_input_is_refused_even_with_force(tmp_path: Path) -> None:
    old = _one_root(tmp_path / "old.sdsnap", [_file("a")])
    new = _one_root(tmp_path / "new.sdsnap", [_file("a", size=3)])
    before = _fingerprint(old)

    with pytest.raises(StoreAccessError, match="is one of the inputs"):
        _diff(old, new, old, force=True)

    assert _fingerprint(old) == before


@pytest.mark.os_posix
def test_the_written_diff_is_private(tmp_path: Path) -> None:
    output = _pair(tmp_path, [_file("a")], [_file("a", size=3)])

    assert stat.S_IMODE(output.stat().st_mode) == 0o600


@pytest.mark.os_agnostic
def test_no_partial_file_is_left(tmp_path: Path) -> None:
    output = _pair(tmp_path, [_file("a")], [_file("a", size=3)])

    assert output.is_file()
    assert list(tmp_path.glob("*" + PARTIAL_SUFFIX)) == []


@pytest.mark.os_agnostic
def test_a_partial_file_of_another_run_is_left_alone(tmp_path: Path) -> None:
    # It may belong to a run that is still writing; a crash's leftover looks the same.
    output = tmp_path / "out.sddiff"
    other = output.with_name(output.name + ".0123456789abcdef" + PARTIAL_SUFFIX)
    other.write_text("another run", encoding="utf-8")
    old = _one_root(tmp_path / "old.sdsnap", [_file("a")])
    new = _one_root(tmp_path / "new.sdsnap", [_file("a", size=3)])

    _diff(old, new, output)

    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["new.sdsnap", "old.sdsnap", "out.sddiff", other.name]
    assert other.read_text(encoding="utf-8") == "another run"


@pytest.mark.os_agnostic
# The other input's stream is still open when one fails; it must be closed before its file is.
@pytest.mark.filterwarnings("error::pytest.PytestUnraisableExceptionWarning")
def test_a_failure_while_writing_leaves_no_partial_file(tmp_path: Path) -> None:
    old = _one_root(tmp_path / "old.sdsnap", [_file("a"), _file("b")])
    new = _one_root(tmp_path / "new.sdsnap", [_file("a"), _file("b", size=3)])
    connection = sqlite3.connect(new.as_uri(), uri=True)
    try:
        connection.execute("UPDATE files SET kind = 'bogus' WHERE rel_path = 'b'")
        connection.commit()
    finally:
        connection.close()
    output = tmp_path / "out.sddiff"

    with pytest.raises(StoreFormatError, match="invalid entry row"):
        _diff(old, new, output, batch_rows=1)

    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["new.sdsnap", "old.sdsnap"]


@pytest.mark.os_agnostic
def test_a_missing_input_is_an_access_error(tmp_path: Path) -> None:
    old = _one_root(tmp_path / "old.sdsnap", [_file("a")])

    with pytest.raises(StoreAccessError, match=r"missing\.sdsnap"):
        _diff(old, tmp_path / "missing.sdsnap", tmp_path / "out.sddiff")

    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["old.sdsnap"]


@pytest.mark.os_agnostic
def test_snapshots_taken_with_different_entry_set_options_warn_per_option_before_unpaired_roots(
    tmp_path: Path,
) -> None:
    records = [_file("a"), _file("b.log")]
    roots_old = {root_info("data", ROOT): records, root_info("gone", "/opt/gone"): [_file("g")]}
    roots_new = {root_info("data", ROOT): [_file("a")]}
    old = _snap(tmp_path / "old.sdsnap", roots_old, options=SnapshotOptions(max_hash_size=100))
    # Both sides hash alike: this test is about the entry-set notices and their order, and a
    # different algorithm adds a notice of its own (see the hash option tests below).
    new = _snap(
        tmp_path / "new.sdsnap",
        roots_new,
        options=SnapshotOptions(max_hash_size=100, excludes=("*.log",), one_file_system=True),
    )
    output = tmp_path / "out.sddiff"

    result = _diff(old, new, output)

    assert [notice.code for notice in result.notices] == [
        NoticeCode.OPTIONS_DIFFER,
        NoticeCode.OPTIONS_DIFFER,
        NoticeCode.UNPAIRED_ROOT,
    ]
    assert [notice.message for notice in result.notices[:2]] == [
        "the new snapshot did not descend into directories on another filesystem and the old one did; "
        "the entries below such a directory are reported as deleted",
        "the snapshots were taken with different exclude rules; an entry one rule set leaves out and the "
        "other records is reported as added or deleted",
    ]
    assert [(row["root"], row["rel_path"], row["category"]) for row in _rows(output)] == [
        ("data", "b.log", "deleted"),
        ("gone", "g", "deleted"),
    ]


@pytest.mark.os_agnostic
def test_a_snapshot_that_descended_where_the_old_one_did_not_warns_of_added_entries(tmp_path: Path) -> None:
    old = _one_root(tmp_path / "old.sdsnap", [_file("a")], options=SnapshotOptions(one_file_system=True))
    new = _one_root(tmp_path / "new.sdsnap", [_file("a")])

    result = _diff(old, new, tmp_path / "out.sddiff")

    assert [notice.message for notice in result.notices] == [
        "the old snapshot did not descend into directories on another filesystem and the new one did; "
        "the entries below such a directory are reported as added"
    ]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "new_options",
    [SnapshotOptions(keep_text_under=1024), SnapshotOptions(signatures=True), SnapshotOptions(system=True)],
    ids=["keep_text_under", "signatures", "system"],
)
def test_options_that_neither_change_the_entry_set_nor_weaken_the_content_compare_do_not_warn(
    tmp_path: Path, new_options: SnapshotOptions
) -> None:
    old = _one_root(tmp_path / "old.sdsnap", [_file("a")])
    new = _one_root(tmp_path / "new.sdsnap", [_file("a")], options=new_options)

    result = _diff(old, new, tmp_path / "out.sddiff")

    assert result.notices == ()


def _hash_algorithm_message(old: str, new: str) -> str:
    return (
        f"the snapshots hashed file content with different algorithms (old: {old}, new: {new}); content is "
        "not compared, so a content change may be missed or show only as metadata"
    )


def _max_hash_size_message(old: str, new: str) -> str:
    return (
        f"the snapshots were taken with a different hash size limit (old: {old}, new: {new}); a file one of "
        "them hashed and the other did not is not compared by content, so a content change may be missed "
        "or show only as metadata"
    )


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("old_algorithm", "new_algorithm"),
    [
        (HashAlgorithm.SHA256, HashAlgorithm.XXH3),
        (HashAlgorithm.BLAKE3, HashAlgorithm.NONE),
        (HashAlgorithm.NONE, HashAlgorithm.SHA256),
    ],
)
def test_a_different_hash_algorithm_warns_that_content_changes_may_be_missed(
    tmp_path: Path, old_algorithm: HashAlgorithm, new_algorithm: HashAlgorithm
) -> None:
    old = _one_root(tmp_path / "old.sdsnap", [_file("a")], hash_algorithm=old_algorithm)
    new = _one_root(tmp_path / "new.sdsnap", [_file("a")], hash_algorithm=new_algorithm)

    result = _diff(old, new, tmp_path / "out.sddiff")

    assert [(notice.code, notice.message) for notice in result.notices] == [
        (NoticeCode.OPTIONS_DIFFER, _hash_algorithm_message(old_algorithm.value, new_algorithm.value))
    ]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("old_limit", "new_limit", "old_text", "new_text"),
    [(None, 1024, "none", "1024 bytes"), (2048, 10, "2048 bytes", "10 bytes")],
    ids=["none-to-limit", "limit-to-limit"],
)
def test_a_different_hash_size_limit_warns_that_content_changes_may_be_missed(
    tmp_path: Path, old_limit: int | None, new_limit: int | None, old_text: str, new_text: str
) -> None:
    old = _one_root(tmp_path / "old.sdsnap", [_file("a")], options=SnapshotOptions(max_hash_size=old_limit))
    new = _one_root(tmp_path / "new.sdsnap", [_file("a")], options=SnapshotOptions(max_hash_size=new_limit))

    result = _diff(old, new, tmp_path / "out.sddiff")

    assert [(notice.code, notice.message) for notice in result.notices] == [
        (NoticeCode.OPTIONS_DIFFER, _max_hash_size_message(old_text, new_text))
    ]


@pytest.mark.os_agnostic
def test_a_different_hash_size_limit_under_different_algorithms_warns_once_for_the_algorithm(tmp_path: Path) -> None:
    old = _one_root(tmp_path / "old.sdsnap", [_file("a")], options=SnapshotOptions(max_hash_size=10))
    new = _one_root(tmp_path / "new.sdsnap", [_file("a")], hash_algorithm=HashAlgorithm.XXH3)

    result = _diff(old, new, tmp_path / "out.sddiff")

    assert [notice.message for notice in result.notices] == [_hash_algorithm_message("sha256", "xxh3")]


@pytest.mark.os_agnostic
def test_a_different_hash_size_limit_without_hashing_on_either_side_does_not_warn(tmp_path: Path) -> None:
    old = _one_root(
        tmp_path / "old.sdsnap",
        [_file("a")],
        hash_algorithm=HashAlgorithm.NONE,
        options=SnapshotOptions(max_hash_size=10),
    )
    new = _one_root(tmp_path / "new.sdsnap", [_file("a")], hash_algorithm=HashAlgorithm.NONE)

    result = _diff(old, new, tmp_path / "out.sddiff")

    assert result.notices == ()


@pytest.mark.os_agnostic
def test_hash_option_notices_follow_the_entry_set_notices(tmp_path: Path) -> None:
    old = _one_root(tmp_path / "old.sdsnap", [_file("a")], options=SnapshotOptions(max_hash_size=10))
    new = _one_root(tmp_path / "new.sdsnap", [_file("a")], options=SnapshotOptions(excludes=("*.log",)))

    result = _diff(old, new, tmp_path / "out.sddiff")

    assert [notice.message for notice in result.notices] == [
        "the snapshots were taken with different exclude rules; an entry one rule set leaves out and the "
        "other records is reported as added or deleted",
        _max_hash_size_message("10 bytes", "none"),
    ]


@pytest.mark.os_agnostic
def test_snapshots_taken_with_the_same_options_do_not_warn(tmp_path: Path) -> None:
    options = SnapshotOptions(excludes=("*.log",), keep_text_under=10)
    old = _one_root(tmp_path / "old.sdsnap", [_file("a")], options=options)
    new = _one_root(tmp_path / "new.sdsnap", [_file("a")], options=options)

    result = _diff(old, new, tmp_path / "out.sddiff")

    assert result.notices == ()


def _entry_errors_message(side: str, count: int, category: str) -> str:
    return (
        f"the {side} snapshot recorded read errors for {count} of its entries (see its error column); "
        f"the entries below a directory it could not list are reported as {category}"
    )


@pytest.mark.os_agnostic
def test_read_errors_in_the_old_snapshot_repeat_entry_errors_naming_the_old_side(tmp_path: Path) -> None:
    old = _one_root(tmp_path / "old.sdsnap", [_dir("keep", error="PermissionError")])
    new = _one_root(tmp_path / "new.sdsnap", [_dir("keep"), _file("keep/x")])

    result = _diff(old, new, tmp_path / "out.sddiff")

    assert [(notice.code, notice.message) for notice in result.notices] == [
        (NoticeCode.ENTRY_ERRORS, _entry_errors_message("old", 1, "added"))
    ]


@pytest.mark.os_agnostic
def test_read_errors_on_both_sides_come_last_old_before_new_and_count_unpaired_roots(tmp_path: Path) -> None:
    old = _snap(
        tmp_path / "old.sdsnap",
        {root_info("data", ROOT): [_file("a", error="PermissionError")]},
        options=SnapshotOptions(excludes=("*.log",)),
    )
    new = _snap(
        tmp_path / "new.sdsnap",
        {
            root_info("data", ROOT): [_file("a"), _dir("d", error="PermissionError")],
            root_info("extra", "/opt/extra"): [_file("e", error="OSError")],
        },
    )

    result = _diff(old, new, tmp_path / "out.sddiff")

    assert [notice.code for notice in result.notices] == [
        NoticeCode.OPTIONS_DIFFER,
        NoticeCode.UNPAIRED_ROOT,
        NoticeCode.ENTRY_ERRORS,
        NoticeCode.ENTRY_ERRORS,
    ]
    assert [notice.message for notice in result.notices[2:]] == [
        _entry_errors_message("old", 1, "added"),
        _entry_errors_message("new", 2, "deleted"),
    ]
