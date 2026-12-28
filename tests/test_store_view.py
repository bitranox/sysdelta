"""The store view: rows of a ``.sdsnap`` or ``.sddiff`` file as pinned mappings, filtered as asked."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

import pytest
from snapshot_factory import root_info, write_snapshot

from sysdelta.adapters.store.diff import diff_snapshots
from sysdelta.adapters.store.view import open_store
from sysdelta.application.models import DIFF_COLUMNS, SNAPSHOT_COLUMNS, DiffRequest, RowQuery
from sysdelta.domain.enums import DiffCategory, EntryKind, IncludeGroup, StoreKind
from sysdelta.domain.errors import SchemaVersionError, StoreFormatError
from sysdelta.domain.records import FileRecord

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from sysdelta.application.ports import OpenStore
    from sysdelta.domain.records import RootInfo

    # Static conformance: the adapter satisfies the port it implements.
    _assert_open_store: OpenStore = open_store

ROOT = "/opt/data"


def _file(rel_path: str, **fields: Any) -> FileRecord:
    values: dict[str, Any] = {"kind": EntryKind.FILE, "size": 1, "mtime_ns": 10, "atime_ns": 10}
    values.update(fields)
    return FileRecord(rel_path=rel_path, **values)


def _dir(rel_path: str) -> FileRecord:
    return FileRecord(rel_path=rel_path, kind=EntryKind.DIR, mtime_ns=10, atime_ns=10)


def _snapshot(path: Path, roots: Mapping[RootInfo, Sequence[FileRecord]], **kwargs: Any) -> Path:
    return write_snapshot(path, roots, **kwargs)


def _one_root(path: Path, records: Sequence[FileRecord], **kwargs: Any) -> Path:
    return _snapshot(path, {root_info("data", ROOT): records}, **kwargs)


def _diff(tmp_path: Path, output_name: str = "out.sddiff") -> Path:
    """A diff with one visible row per plain category and one row per hidden group.

    ``added.txt`` added, ``gone.txt`` deleted, ``mod.txt`` modified (visible); ``noisy.txt`` an
    access-time-only change (noise), ``sub/.cache/v`` added in a cache area (volatile), and
    ``before.sdsnap`` the earlier snapshot itself (self).
    """
    old = _one_root(
        tmp_path / "old.sdsnap",
        [_dir("."), _file("gone.txt"), _file("noisy.txt"), _file("mod.txt")],
        outputs={"data": "before.sdsnap"},
    )
    new = _one_root(
        tmp_path / "new.sdsnap",
        [
            _dir("."),
            _file("noisy.txt", atime_ns=99),
            _file("mod.txt", size=2),
            _file("added.txt"),
            _file("sub/.cache/v"),
            _file("before.sdsnap"),
        ],
    )
    output = tmp_path / output_name
    diff_snapshots(DiffRequest(old=old, new=new, output=output, tool_version="0.0.0"))
    return output


def _rows(path: Path, query: RowQuery) -> list[Mapping[str, object]]:
    view = open_store(path)
    try:
        return [dict(row) for row in view.rows(query)]
    finally:
        view.close()


def _rel_paths(path: Path, query: RowQuery) -> list[object]:
    return [row["rel_path"] for row in _rows(path, query)]


@pytest.mark.os_agnostic
def test_the_kind_is_read_from_the_file_not_its_name(tmp_path: Path) -> None:
    diff = _diff(tmp_path, "x.sdsnap")
    snapshot = _one_root(tmp_path / "y.sddiff", [_file("a")])

    kinds: list[StoreKind] = []
    for path in (diff, snapshot):
        view = open_store(path)
        kinds.append(view.kind)
        view.close()

    assert kinds == [StoreKind.DIFF, StoreKind.SNAPSHOT]


@pytest.mark.os_agnostic
def test_a_snapshot_row_has_exactly_the_pinned_keys(tmp_path: Path) -> None:
    path = _one_root(tmp_path / "s.sdsnap", [_dir("."), _file("a", owner="root", group="wheel")])

    rows = _rows(path, RowQuery())

    assert [list(row) for row in rows] == [list(SNAPSHOT_COLUMNS)] * 2
    assert [(row["root"], row["path"], row["kind"], row["group"]) for row in rows] == [
        ("data", ROOT, "dir", None),
        ("data", ROOT + "/a", "file", "wheel"),
    ]


@pytest.mark.os_agnostic
def test_a_diff_row_has_exactly_the_pinned_keys(tmp_path: Path) -> None:
    rows = _rows(_diff(tmp_path), RowQuery(all_rows=True))

    assert rows
    assert all(list(row) == list(DIFF_COLUMNS) for row in rows)
    assert {row["path"] for row in rows} >= {ROOT + "/added.txt", ROOT + "/sub/.cache/v"}


@pytest.mark.os_agnostic
def test_snapshot_rows_are_ordered_by_root_label_then_key(tmp_path: Path) -> None:
    roots = {root_info("b", "/opt/b"): [_file("z"), _file("a")], root_info("a", "/opt/a"): [_file("m")]}
    path = _snapshot(tmp_path / "s.sdsnap", roots)

    rows = _rows(path, RowQuery())

    assert [(row["root"], row["rel_path"]) for row in rows] == [("a", "m"), ("b", "a"), ("b", "z")]


@pytest.mark.os_agnostic
def test_changed_is_a_list_and_flags_are_integers(tmp_path: Path) -> None:
    rows = {row["rel_path"]: row for row in _rows(_diff(tmp_path), RowQuery(all_rows=True))}

    noisy = rows["noisy.txt"]
    assert noisy["changed"] == ["atime_ns"]
    assert type(noisy["changed"]) is list
    assert (type(noisy["noise"]), type(noisy["volatile"])) == (int, int)
    assert (noisy["noise"], noisy["volatile"]) == (1, 0)
    assert (rows["sub/.cache/v"]["noise"], rows["sub/.cache/v"]["volatile"]) == (0, 1)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("group", "rel_path"),
    [(IncludeGroup.SELF, "before.sdsnap"), (IncludeGroup.NOISE, "noisy.txt"), (IncludeGroup.VOLATILE, "sub/.cache/v")],
    ids=["self", "noise", "volatile"],
)
def test_hidden_groups_are_filtered_unless_included(tmp_path: Path, group: IncludeGroup, rel_path: str) -> None:
    diff = _diff(tmp_path)

    hidden = _rel_paths(diff, RowQuery())
    shown = _rel_paths(diff, RowQuery(include=frozenset({group})))

    assert sorted(map(str, hidden)) == ["added.txt", "gone.txt", "mod.txt"]
    assert sorted(map(str, shown)) == sorted(["added.txt", "gone.txt", "mod.txt", rel_path])


@pytest.mark.os_agnostic
def test_category_filter_keeps_only_those_categories(tmp_path: Path) -> None:
    diff = _diff(tmp_path)
    added_or_deleted = frozenset({DiffCategory.ADDED, DiffCategory.DELETED})
    everything = frozenset(IncludeGroup)

    plain = _rel_paths(diff, RowQuery(categories=added_or_deleted))
    with_hidden = _rel_paths(diff, RowQuery(categories=added_or_deleted, include=everything))
    self_hidden = _rel_paths(diff, RowQuery(categories=frozenset({DiffCategory.SELF})))
    self_shown = _rel_paths(diff, RowQuery(categories=frozenset({DiffCategory.SELF}), include=everything))

    assert sorted(map(str, plain)) == ["added.txt", "gone.txt"]
    assert sorted(map(str, with_hidden)) == ["added.txt", "gone.txt", "sub/.cache/v"]
    assert self_hidden == []
    assert self_shown == ["before.sdsnap"]


@pytest.mark.os_agnostic
def test_the_path_glob_crosses_directories(tmp_path: Path) -> None:
    path = _one_root(tmp_path / "s.sdsnap", [_file("a/deep/x.txt"), _file("deep/y.txt"), _file("a/deep/z.md")])

    found = _rel_paths(path, RowQuery(path_glob="*/deep/*.txt"))

    assert found == ["a/deep/x.txt", "deep/y.txt"]


@pytest.mark.os_agnostic
def test_the_path_glob_folds_case_on_a_case_insensitive_root(tmp_path: Path) -> None:
    roots = {
        root_info("folded", "/opt/ci", case_insensitive=True): [_file("Dir/File.TXT")],
        root_info("exact", "/opt/cs"): [_file("Dir/File.TXT")],
    }
    path = _snapshot(tmp_path / "s.sdsnap", roots)

    rows = _rows(path, RowQuery(path_glob="*/DIR/file.txt"))

    assert [row["root"] for row in rows] == ["folded"]


@pytest.mark.os_agnostic
def test_a_backslash_glob_matches_a_slash_path(tmp_path: Path) -> None:
    path = _one_root(tmp_path / "s.sdsnap", [_file("sub/x.txt"), _file("y.txt")])

    found = _rel_paths(path, RowQuery(path_glob="*\\sub\\*.txt"))

    assert found == ["sub/x.txt"]


@pytest.mark.os_agnostic
def test_a_slash_glob_matches_a_backslash_root(tmp_path: Path) -> None:
    roots = {root_info("win", "C:\\data"): [_file("sub/x.txt"), _file("y.txt")]}
    path = _snapshot(tmp_path / "s.sdsnap", roots)

    rows = _rows(path, RowQuery(path_glob="C:/data/sub/*"))

    assert [row["path"] for row in rows] == ["C:\\data\\sub\\x.txt"]


@pytest.mark.os_agnostic
def test_the_path_glob_applies_to_a_diff(tmp_path: Path) -> None:
    found = _rel_paths(_diff(tmp_path), RowQuery(path_glob="*/m*", include=frozenset(IncludeGroup)))

    assert found == ["mod.txt"]


@pytest.mark.os_agnostic
def test_all_rows_ignores_every_filter(tmp_path: Path) -> None:
    diff = _diff(tmp_path)
    query = RowQuery(categories=frozenset({DiffCategory.ADDED}), path_glob="nothing", all_rows=True)

    found = _rel_paths(diff, query)

    assert sorted(map(str, found)) == [
        "added.txt",
        "before.sdsnap",
        "gone.txt",
        "mod.txt",
        "noisy.txt",
        "sub/.cache/v",
    ]


@pytest.mark.os_agnostic
def test_a_foreign_file_is_refused(tmp_path: Path) -> None:
    text = tmp_path / "notes.sdsnap"
    text.write_text("not a database at all, just some text that is long enough\n" * 20, encoding="utf-8")
    other = tmp_path / "other.sddiff"
    connection = sqlite3.connect(other)
    connection.execute("CREATE TABLE t (x INTEGER)")
    connection.commit()
    connection.close()

    for path in (text, other):
        with pytest.raises(StoreFormatError) as caught:
            open_store(path)
        assert str(path) in str(caught.value)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("version", "advice"),
    [
        (1, "compare the two snapshots again"),
        (2, "compare the two snapshots again"),
        (3, "compare the two snapshots again"),
        (5, "upgrade sysdelta to read it"),
        (99, "upgrade sysdelta to read it"),
    ],
)
def test_an_unknown_schema_version_is_refused(tmp_path: Path, version: int, advice: str) -> None:
    diff = _diff(tmp_path)
    connection = sqlite3.connect(diff)
    connection.execute(f"PRAGMA user_version = {version}")
    connection.commit()
    connection.close()

    with pytest.raises(SchemaVersionError) as caught:
        open_store(diff)
    assert str(caught.value) == (
        f"{diff}: diff schema version {version} is not supported (this release reads version 4); {advice}"
    )


@pytest.mark.os_agnostic
def test_a_corrupt_changed_value_is_a_format_error(tmp_path: Path) -> None:
    diff = _diff(tmp_path)
    connection = sqlite3.connect(diff)
    connection.execute("UPDATE changes SET changed = '{\"a\": 1}'")
    connection.commit()
    connection.close()

    view = open_store(diff)
    try:
        with pytest.raises(StoreFormatError, match="changed"):
            list(view.rows(RowQuery(all_rows=True)))
    finally:
        view.close()


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("column", "damage"),
    [
        ("rel_path", "x'01'"),
        ("old_rel_path", "x'01'"),
        ("path", "x'01'"),
        ("old_kind", "'bogus'"),
        ("new_kind", "'bogus'"),
        ("old_kind", "x'01'"),
        ("old_size", "'x'"),
        ("new_size", "'x'"),
        ("new_size", "1.5"),
        ("old_mtime_ns", "'x'"),
        ("new_mtime_ns", "'x'"),
        ("old_hash", "x'01'"),
        ("new_hash", "x'01'"),
        ("value_name", "x'01'"),
        ("old_value_name", "x'01'"),
    ],
)
def test_every_change_column_is_validated(tmp_path: Path, column: str, damage: str) -> None:
    """A damaged .sddiff is refused like a damaged .sdsnap, naming the column."""
    diff = _diff(tmp_path)
    connection = sqlite3.connect(diff)
    connection.execute(f"UPDATE changes SET {column} = {damage} WHERE rel_path = 'mod.txt'")  # noqa: S608 - fixed test literals
    connection.commit()
    connection.close()

    view = open_store(diff)
    try:
        with pytest.raises(StoreFormatError, match=f"invalid change row: {column}"):
            list(view.rows(RowQuery(all_rows=True)))
    finally:
        view.close()


@pytest.mark.os_agnostic
def test_valid_change_rows_keep_their_values(tmp_path: Path) -> None:
    rows = {row["rel_path"]: row for row in _rows(_diff(tmp_path), RowQuery(all_rows=True))}
    added = rows["added.txt"]
    modified = rows["mod.txt"]
    assert (added["old_kind"], added["new_kind"], added["old_size"], added["new_size"]) == (None, "file", None, 1)
    assert (modified["old_size"], modified["new_size"], modified["new_mtime_ns"]) == (1, 2, 10)
