"""The ``.sdsnap`` snapshot store: pinned schema, writer, reader and the output refusals."""

from __future__ import annotations

import dataclasses
import hashlib
import itertools
import json
import os
import sqlite3
import stat
import sys
import tracemalloc
from typing import TYPE_CHECKING, cast

import pytest
from fs_walk_helpers import decomposed_names_survive, names_fold_case
from hypothesis import given, settings
from hypothesis import strategies as st

from sysdelta.adapters.store.connection import (
    CACHE_SIZE_KIB,
    create_partial,
    open_reader,
    open_writer,
    other_partials,
    partial_name,
)
from sysdelta.adapters.store.snapshot import (
    PARTIAL_SUFFIX,
    SNAPSHOT_APPLICATION_ID,
    SNAPSHOT_SCHEMA_VERSION,
    create_snapshot,
    open_snapshot,
)
from sysdelta.application.models import SNAPSHOT_COLUMNS
from sysdelta.domain.enums import Capability, EntryKind, ExeType, HashAlgorithm, HashState, OwnRole, SourceKind
from sysdelta.domain.errors import OutputExistsError, SchemaVersionError, StoreAccessError, StoreFormatError
from sysdelta.domain.paths import match_key, partial_owner, safe_text
from sysdelta.domain.records import FileRecord, OwnEntry, RootInfo, SnapshotMeta, SnapshotOptions

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from pathlib import Path

    from sysdelta.application.ports import CreateSnapshot

    # Static conformance: the adapter satisfies the port it implements.
    _assert_create_snapshot: CreateSnapshot = create_snapshot


PINNED_FILES_COLUMNS = (
    "root_id",
    "match_key",
    "rel_path",
    "kind",
    "size",
    "mode",
    "uid",
    "gid",
    "owner",
    "grp",
    "win_attributes",
    "reparse_tag",
    "link_target",
    "file_id",
    "name_key",
    "nlink",
    "mtime_ns",
    "ctime_ns",
    "atime_ns",
    "birth_ns",
    "acl_hash",
    "acl_text",
    "exe_type",
    "signature",
    "hash_state",
    "content_hash",
    "text_content",
    "error",
    "exact_times",
)
PINNED_ROOTS_COLUMNS = (
    "root_id",
    "label",
    "source_kind",
    "os_path",
    "fs_type",
    "case_insensitive",
    "capabilities",
    "entries",
    "errors",
)
PINNED_META_KEYS = {
    "format",
    "schema_version",
    "tool_version",
    "host",
    "os",
    "os_release",
    "started_utc",
    "finished_utc",
    "hash_algorithm",
    "atime_policy",
    "options",
    "self_paths",
    "self_programs",
}


def _root(label: str = "data", *, case_insensitive: bool = False, os_path: str = "/tmp/data") -> RootInfo:
    return RootInfo(
        label=label,
        source_kind=SourceKind.PATH,
        os_path=os_path,
        fs_type="ext4",
        case_insensitive=case_insensitive,
        capabilities=frozenset({Capability.OWNER, Capability.MODE}),
    )


def _meta(self_paths: tuple[str, ...] = ()) -> SnapshotMeta:
    return SnapshotMeta(
        tool_version="0.0.0",
        host="host1",
        os="linux",
        os_release="6.0",
        started_utc="2026-01-01T00:00:00.000000Z",
        finished_utc="2026-01-01T00:00:01.000000Z",
        hash_algorithm=HashAlgorithm.SHA256,
        options=SnapshotOptions(max_hash_size=100, excludes=("/tmp/x",)),
        self_paths=self_paths,
        atime_policy="not_guaranteed",
    )


def _file(
    rel_path: str, *, file_id: str | None = None, name_key: str | None = None, error: str | None = None
) -> FileRecord:
    return FileRecord(rel_path=rel_path, kind=EntryKind.FILE, file_id=file_id, name_key=name_key, error=error)


def _snapshot(path: Path, *groups: tuple[RootInfo, Sequence[FileRecord]], self_paths: tuple[str, ...] = ()) -> Path:
    writer = create_snapshot(path, force=False)
    for info, records in groups:
        root_id = writer.add_root(info)
        writer.add_files(root_id, records)
    writer.finish(_meta(self_paths))
    return path


def _stored(path: Path) -> list[tuple[str, FileRecord]]:
    """The entries of root 1 as ``(match_key, record)``, in the order the store reads them."""
    with open_snapshot(path) as reader:
        return list(reader.root_files(1))


def _stored_names(path: Path) -> list[tuple[str, str]]:
    return [(key, record.rel_path) for key, record in _stored(path)]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.os_agnostic
def test_a_finished_snapshot_has_the_pinned_schema(tmp_path: Path) -> None:
    path = _snapshot(tmp_path / "s.sdsnap", (_root(), [_file("a")]))
    connection = sqlite3.connect(path)
    try:
        assert connection.execute("PRAGMA application_id").fetchone()[0] == SNAPSHOT_APPLICATION_ID == 1396986673
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SNAPSHOT_SCHEMA_VERSION == 4
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert tables == {"meta", "roots", "files", "own_entries", "registry_keys", "registry_values"}
        files = tuple(row[1] for row in connection.execute("PRAGMA table_info(files)"))
        key = {row[5]: (row[1], row[3]) for row in connection.execute("PRAGMA table_info(files)") if row[5]}
        roots = tuple(row[1] for row in connection.execute("PRAGMA table_info(roots)"))
    finally:
        connection.close()
    assert files == PINNED_FILES_COLUMNS
    assert key == {1: ("root_id", 1), 2: ("match_key", 1), 3: ("rel_path", 1), 4: ("name_key", 1)}
    assert roots == PINNED_ROOTS_COLUMNS


@pytest.mark.os_agnostic
def test_meta_holds_exactly_the_pinned_keys(tmp_path: Path) -> None:
    path = _snapshot(tmp_path / "s.sdsnap", (_root(), [_file("a")]), self_paths=("/tmp/s.sdsnap",))
    connection = sqlite3.connect(path)
    try:
        meta = dict(connection.execute("SELECT key, value FROM meta").fetchall())
    finally:
        connection.close()
    assert set(meta) == PINNED_META_KEYS
    assert meta["format"] == "sdsnap"
    assert meta["schema_version"] == "4"
    options: object = json.loads(meta["options"])
    assert isinstance(options, dict)
    assert set(cast("dict[str, object]", options)) == {
        "max_hash_size",
        "keep_text_under",
        "one_file_system",
        "signatures",
        "excludes",
        "system",
    }
    assert json.loads(meta["self_paths"]) == ["/tmp/s.sdsnap"]


@pytest.mark.os_agnostic
def test_records_round_trip_through_the_reader(tmp_path: Path) -> None:
    """Every field comes back, except kept text, which stays in the table (the readers skip it)."""
    full = FileRecord(
        rel_path="a/b.bin",
        kind=EntryKind.FILE,
        size=10,
        mode=0o100644,
        uid=1000,
        gid=1001,
        owner="user",
        group="staff",
        win_attributes=32,
        reparse_tag=0xA000000C,
        link_target="c",
        file_id=str(2**64 - 1),
        name_key="61",
        nlink=2,
        mtime_ns=1_700_000_000_123_456_789,
        ctime_ns=1_700_000_001_000_000_000,
        atime_ns=1_700_000_002_000_000_000,
        birth_ns=1_600_000_000_000_000_000,
        acl_hash="abc",
        acl_text="user::rw-",
        exe_type=ExeType.ELF,
        signature="signed",
        hash_state=HashState.HASHED,
        content_hash="deadbeef",
        text_content="hello",
        error="PermissionError",
    )
    minimal = FileRecord(rel_path=".", kind=EntryKind.DIR)
    path = _snapshot(tmp_path / "s.sdsnap", (_root(), [full, minimal]))
    with open_snapshot(path) as reader:
        records = [record for _, record in reader.files()]
        assert reader.meta == _meta()
        assert [stored.info for stored in reader.roots()] == [_root()]
    without_text = dataclasses.replace(full, text_content=None)
    assert sorted(records, key=lambda record: record.rel_path) == [minimal, without_text]
    assert _stored_texts(path) == {".": None, "a/b.bin": "hello"}


@pytest.mark.os_agnostic
def test_the_reader_orders_by_label_then_match_key(tmp_path: Path) -> None:
    path = _snapshot(
        tmp_path / "s.sdsnap",
        (_root("b"), [_file("z"), _file("a")]),
        (_root("a"), [_file("y"), _file("b")]),
    )
    with open_snapshot(path) as reader:
        pairs = [(label, record.rel_path) for label, record in reader.files()]
        only_b = [record.rel_path for _, record in reader.files("b")]
        assert [stored.info.label for stored in reader.roots()] == ["b", "a"]
    assert pairs == [("a", "b"), ("a", "y"), ("b", "a"), ("b", "z")]
    assert only_b == ["a", "z"]


@pytest.mark.os_agnostic
def test_a_case_insensitive_root_stores_the_folded_key(tmp_path: Path) -> None:
    path = _snapshot(tmp_path / "s.sdsnap", (_root(case_insensitive=True), [_file("Dir/File.TXT")]))
    assert _stored_names(path) == [("dir/file.txt", "Dir/File.TXT")]


SHARP = "stra" + chr(0xDF) + "e"


@pytest.mark.os_agnostic
def test_two_names_folding_to_one_key_are_both_kept(tmp_path: Path) -> None:
    path = _snapshot(tmp_path / "s.sdsnap", (_root(case_insensitive=True), [_file("strasse"), _file(SHARP)]))
    assert _stored_names(path) == [("strasse", "strasse"), ("strasse", SHARP)]


@pytest.mark.os_agnostic
def test_colliding_keys_do_not_depend_on_arrival_order(tmp_path: Path) -> None:
    root = _root(case_insensitive=True)
    forward = _stored_names(_snapshot(tmp_path / "f.sdsnap", (root, [_file("strasse"), _file(SHARP)])))
    backward = _stored_names(_snapshot(tmp_path / "b.sdsnap", (root, [_file(SHARP), _file("strasse")])))
    writer = create_snapshot(tmp_path / "two.sdsnap", force=False)
    root_id = writer.add_root(root)
    writer.add_files(root_id, [_file(SHARP)])
    writer.add_files(root_id, [_file("strasse")])
    writer.finish(_meta())
    split = _stored_names(tmp_path / "two.sdsnap")
    assert forward == backward == split
    assert forward == [("strasse", "strasse"), ("strasse", SHARP)]


UNREAD = "PermissionError"


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("listed", "kept"),
    [
        ([("1", None), ("2", None)], ("2", None)),
        ([("1", None), ("2", UNREAD)], ("1", None)),
        ([("1", UNREAD), ("2", None)], ("2", None)),
        ([("1", UNREAD), ("2", UNREAD)], ("2", UNREAD)),
        ([("1", UNREAD), ("2", None), ("3", UNREAD)], ("2", None)),
    ],
    ids=["good-good", "good-error", "error-good", "error-error", "error-good-error"],
)
@pytest.mark.parametrize("batches", ["one", "each"])
def test_a_name_listed_twice_keeps_the_later_row_that_could_be_read(
    tmp_path: Path, listed: list[tuple[str, str | None]], kept: tuple[str, str | None], batches: str
) -> None:
    """The whole row wins, not single columns, and the counters count what is stored."""
    records = [_file("x", file_id=file_id, error=error) for file_id, error in listed]
    writer = create_snapshot(tmp_path / "s.sdsnap", force=False)
    root_id = writer.add_root(_root())
    for batch in [records] if batches == "one" else [[record] for record in records]:
        writer.add_files(root_id, batch)
    writer.finish(_meta())

    assert [(record.file_id, record.error) for _, record in _stored(tmp_path / "s.sdsnap")] == [kept]
    with open_snapshot(tmp_path / "s.sdsnap") as reader:
        (root,) = reader.roots()
    assert (root.entries, root.errors) == (1, int(kept[1] is not None))


@pytest.mark.os_agnostic
def test_the_later_listing_replaces_every_column(tmp_path: Path) -> None:
    """Nothing of the first listing is left in the row, not even where the second one has no value."""
    first = FileRecord(
        rel_path="x",
        kind=EntryKind.FILE,
        size=10,
        mode=0o100644,
        uid=1,
        gid=2,
        owner="user",
        group="staff",
        win_attributes=32,
        reparse_tag=1,
        link_target="c",
        file_id="7",
        nlink=2,
        mtime_ns=2**63,
        ctime_ns=4,
        atime_ns=5,
        birth_ns=6,
        acl_hash="abc",
        acl_text="user::rw-",
        exe_type=ExeType.ELF,
        signature="signed",
        hash_state=HashState.HASHED,
        content_hash="deadbeef",
        text_content="hello",
        error="PermissionError",
    )
    second = FileRecord(rel_path="x", kind=EntryKind.DIR)
    path = _snapshot(tmp_path / "s.sdsnap", (_root(), [first, second]))
    assert _stored(path) == [("x", second)]
    assert _stored_texts(path) == {"x": None}


@pytest.mark.os_agnostic
def test_three_names_folding_to_one_key_are_all_kept(tmp_path: Path) -> None:
    names = ["STRASSE", "strasse", SHARP]
    for number, order in enumerate(itertools.permutations(names)):
        path = _snapshot(tmp_path / f"s{number}.sdsnap", (_root(case_insensitive=True), [_file(n) for n in order]))
        assert _stored_names(path) == [("strasse", name) for name in names], order


@pytest.mark.os_agnostic
@pytest.mark.parametrize("file_id", [None, "5"])
def test_entries_with_one_rel_path_and_no_distinct_file_id_are_all_kept(tmp_path: Path, file_id: str | None) -> None:
    """Names that are not valid text can escape to one path; the raw name keeps them apart."""
    records = [_file("x", file_id=file_id, name_key=name_key) for name_key in (None, "61ff", "62ff")]
    for number, order in enumerate(itertools.permutations(records)):
        path = _snapshot(tmp_path / f"s{number}.sdsnap", (_root(), list(order)))
        assert _stored(path) == [("x", record) for record in records], order


@pytest.mark.os_agnostic
def test_root_files_yields_the_stored_key(tmp_path: Path) -> None:
    path = _snapshot(tmp_path / "s.sdsnap", (_root(case_insensitive=True), [_file(SHARP), _file("strasse")]))
    with open_snapshot(path) as reader:
        pairs = [(key, record.rel_path) for key, record in reader.root_files(1)]
    assert pairs == [("strasse", "strasse"), ("strasse", SHARP)]


#: A separator byte, case pairs, one letter that folds to two, and characters on both sides of the
#: surrogate range, where UTF-16 and code point order differ.
_NAME_PARTS = st.sampled_from(["a", "A", "\x1f", "/", "ss", chr(0xDF), chr(0xFFFD), chr(0x1F600)])


@pytest.mark.os_agnostic
@settings(max_examples=60, deadline=None)
@given(
    names=st.sets(
        st.tuples(st.lists(_NAME_PARTS, min_size=1, max_size=4).map("".join), st.sampled_from([None, "61ff", "62"])),
        max_size=12,
    )
)
def test_every_read_is_in_the_order_the_pairing_needs(
    tmp_path_factory: pytest.TempPathFactory, names: set[tuple[str, str | None]]
) -> None:
    directory = tmp_path_factory.mktemp("order")
    records = [_file(name, name_key=name_key) for name, name_key in names]
    path = _snapshot(directory / "s.sdsnap", (_root(case_insensitive=True), records))

    expected = sorted((match_key(name, case_insensitive=True), name, name_key or "") for name, name_key in names)
    with open_snapshot(path) as reader:
        keyed = [(key, record.rel_path, record.name_key or "") for key, record in reader.root_files(1)]
        listed = [(record.rel_path, record.name_key or "") for _, record in reader.files()]
        of_label = [(record.rel_path, record.name_key or "") for _, record in reader.files("data")]
    assert keyed == expected
    assert listed == of_label == [key[1:] for key in expected]


_OWN = (
    OwnEntry(rel_path=".", role=OwnRole.FOLDER),
    OwnEntry(rel_path="out.sdsnap", role=OwnRole.FILE),
    OwnEntry(rel_path="d\\udcff/out.sdsnap", name_key=b"d\xff/out.sdsnap".hex(), role=OwnRole.FILE),
)
_OTHER_OWN = OwnEntry(rel_path="other.sdsnap", role=OwnRole.FILE)


def _snapshot_with_own_entries(path: Path) -> Path:
    """A snapshot of the roots ``a`` (with the entries ``_OWN``, given twice) and ``b`` (with ``_OTHER_OWN``)."""
    writer = create_snapshot(path, force=False)
    first = writer.add_root(_root("a"))
    second = writer.add_root(_root("b"))
    writer.add_own_entries(second, (_OTHER_OWN,))
    writer.add_own_entries(first, _OWN)
    writer.add_own_entries(first, _OWN)
    writer.finish(_meta())
    return path


@pytest.mark.os_agnostic
def test_own_entries_are_stored_per_root_and_each_once(tmp_path: Path) -> None:
    with open_snapshot(_snapshot_with_own_entries(tmp_path / "s.sdsnap")) as reader:
        assert sorted(reader.own_entries(1), key=lambda entry: entry.rel_path) == sorted(
            _OWN, key=lambda entry: entry.rel_path
        )
        assert list(reader.own_entries(2)) == [_OTHER_OWN]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "damage",
    [
        pytest.param("UPDATE own_entries SET role = 'disk'", id="role"),
        pytest.param("UPDATE own_entries SET name_key = 'zz'", id="name-key"),
        pytest.param("UPDATE own_entries SET rel_path = x'01'", id="path"),
    ],
)
def test_a_damaged_own_entry_is_refused(tmp_path: Path, damage: str) -> None:
    path = _snapshot_with_own_entries(tmp_path / "s.sdsnap")
    connection = sqlite3.connect(path)
    connection.execute("DELETE FROM own_entries WHERE rel_path <> '.'")
    connection.execute(damage)
    connection.commit()
    connection.close()

    with open_snapshot(path) as reader, pytest.raises(StoreFormatError, match="invalid own entry row"):
        list(reader.own_entries(1))


@pytest.mark.os_agnostic
def test_the_column_tuple_matches_the_files_table() -> None:
    stored = {"grp" if name == "group" else name for name in SNAPSHOT_COLUMNS if name not in {"root", "path"}}
    stored -= {"value_name", "value_type", "data"}
    assert stored <= set(PINNED_FILES_COLUMNS)
    # exact_times is read into the time columns of a row, not exported as a column of its own.
    assert set(PINNED_FILES_COLUMNS) - stored == {"root_id", "match_key", "name_key", "text_content", "exact_times"}


@pytest.mark.os_agnostic
def test_every_connection_uses_the_small_page_cache(tmp_path: Path) -> None:
    assert CACHE_SIZE_KIB == 256
    writer = open_writer(tmp_path / "w.db")
    try:
        assert writer.execute("PRAGMA cache_size").fetchone()[0] == -256
    finally:
        writer.close()
    path = _snapshot(tmp_path / "s.sdsnap", (_root(), [_file("a")]))
    reader = open_reader(path)
    try:
        assert reader.execute("PRAGMA cache_size").fetchone()[0] == -256
    finally:
        reader.close()


@pytest.mark.os_agnostic
def test_a_file_name_with_uri_characters_opens(tmp_path: Path) -> None:
    # Windows forbids "?" in a file name; "#" and "%" still exercise the URI escaping there.
    name = "we#ird%50.sdsnap" if sys.platform == "win32" else "we?ird#50%.sdsnap"
    path = _snapshot(tmp_path / name, (_root(), [_file("a")]))
    assert sorted(entry.name for entry in tmp_path.iterdir()) == [name]
    with open_snapshot(path) as reader:
        assert [record.rel_path for _, record in reader.files()] == ["a"]


@pytest.mark.os_agnostic
def test_a_missing_parent_directory_is_a_store_access_error(tmp_path: Path) -> None:
    output = tmp_path / "missing" / "s.sdsnap"
    with pytest.raises(StoreAccessError) as caught:
        create_snapshot(output, force=False)
    assert str(output) in str(caught.value)
    # The partial file is created before SQLite opens it, so the OS reports the missing directory.
    assert isinstance(caught.value.__cause__, FileNotFoundError)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("force", [False, True])
def test_an_output_that_is_a_directory_is_a_store_access_error(tmp_path: Path, force: bool) -> None:
    output = tmp_path / "s.sdsnap"
    output.mkdir()
    with pytest.raises(StoreAccessError) as caught:
        create_snapshot(output, force=force)
    assert str(output) in str(caught.value)
    assert caught.value.__cause__ is None
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["s.sdsnap"]


@pytest.mark.os_posix
@pytest.mark.parametrize("force", [False, True])
def test_an_output_that_is_not_a_regular_file_is_refused(tmp_path: Path, force: bool) -> None:
    if sys.platform == "win32":
        pytest.skip("os.mkfifo does not exist on Windows")
    output = tmp_path / "s.sdsnap"
    os.mkfifo(output)
    with pytest.raises(StoreAccessError, match="not a regular file") as caught:
        create_snapshot(output, force=force)
    assert str(output) in str(caught.value)
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["s.sdsnap"]
    assert stat.S_ISFIFO(output.stat().st_mode)


@pytest.mark.os_posix
def test_the_snapshot_file_is_private_to_its_owner(tmp_path: Path) -> None:
    old_umask = os.umask(0o022)
    try:
        writer = create_snapshot(tmp_path / "s.sdsnap", force=False)
        partial_mode = stat.S_IMODE(writer.partial_path.stat().st_mode)
        writer.add_root(_root())
        writer.finish(_meta())
    finally:
        os.umask(old_umask)
    assert partial_mode == 0o600
    assert stat.S_IMODE((tmp_path / "s.sdsnap").stat().st_mode) == 0o600


@pytest.mark.os_agnostic
def test_text_with_a_lone_surrogate_is_stored_escaped(tmp_path: Path) -> None:
    lone = chr(0xDCFF)
    record = FileRecord(rel_path="a", kind=EntryKind.FILE, owner="u" + lone, group="g" + lone)
    root = _root(os_path="/tmp/d" + lone)
    path = _snapshot(tmp_path / "s.sdsnap", (root, [record]), self_paths=("/tmp/s" + lone,))
    with open_snapshot(path) as reader:
        stored = next(iter(reader.files()))[1]
        assert reader.roots()[0].info.os_path == safe_text("/tmp/d" + lone)
        assert reader.meta.self_paths == (safe_text("/tmp/s" + lone),)
    assert stored.owner == safe_text("u" + lone)
    assert stored.group == safe_text("g" + lone)


def _many_records(count: int) -> Iterator[FileRecord]:
    for number in range(count):
        # Every tenth record folds to the key of its predecessor on a case-insensitive root.
        name = f"DIR/FILE{number - 1:06d}" if number % 10 == 9 else f"dir/file{number:06d}"
        yield FileRecord(rel_path=name, kind=EntryKind.FILE, size=number)


@pytest.mark.os_agnostic
def test_the_writer_holds_nothing_per_entry(tmp_path: Path) -> None:
    writer = create_snapshot(tmp_path / "s.sdsnap", force=False)
    root_id = writer.add_root(_root(case_insensitive=True))
    batches = itertools.batched(_many_records(20_000), 100)
    tracemalloc.start()
    try:
        for batch in itertools.islice(batches, 20):
            writer.add_files(root_id, batch)
        baseline = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        for batch in batches:
            writer.add_files(root_id, batch)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    writer.finish(_meta())
    assert peak - baseline <= 512 * 1024
    with open_snapshot(tmp_path / "s.sdsnap") as reader:
        assert reader.roots()[0].entries == 20_000


@pytest.mark.os_agnostic
def test_root_counters_count_rows_and_errors(tmp_path: Path) -> None:
    path = _snapshot(
        tmp_path / "s.sdsnap",
        (_root("a"), [_file("x"), _file("y", error="PermissionError"), _file("z")]),
        (_root("b"), []),
    )
    with open_snapshot(path) as reader:
        counters = [(stored.root_id, stored.entries, stored.errors) for stored in reader.roots()]
    assert counters == [(1, 3, 1), (2, 0, 0)]


@pytest.mark.os_agnostic
def test_nothing_but_the_partial_file_exists_before_finish(tmp_path: Path) -> None:
    writer = create_snapshot(tmp_path / "s.sdsnap", force=False)
    writer.add_files(writer.add_root(_root()), [_file("a")])
    assert [entry.name for entry in tmp_path.iterdir()] == [writer.partial_path.name]
    assert writer.partial_path.name.startswith("s.sdsnap.")
    assert writer.partial_path.name.endswith(PARTIAL_SUFFIX)
    writer.abort()


@pytest.mark.os_agnostic
def test_every_partial_name_is_one_the_own_file_rule_recognises(tmp_path: Path) -> None:
    # The writer names the file and the walker and diff recognise it; one rule must serve both.
    output = tmp_path / "s.sdsnap"
    assert {partial_owner(partial_name(output)) for _ in range(64)} == {"s.sdsnap"}


@pytest.mark.os_agnostic
def test_the_writer_lists_the_partial_files_of_its_output_other_than_its_own(tmp_path: Path) -> None:
    leftovers = ("s.sdsnap.0123456789abcdef.partial", "s.sdsnap.fedcba9876543210.partial")
    others = ("s.sdsnap.0123456789abcde.partial", "t.sdsnap.0123456789abcdef.partial", "s.sdsnap")
    for name in (*leftovers, *others):
        (tmp_path / name).write_bytes(b"x")
    writer = create_snapshot(tmp_path / "s.sdsnap", force=True)

    found = sorted(path.name for path in writer.leftover_partials())
    writer.abort()

    assert found == sorted(leftovers)
    assert all((tmp_path / name).exists() for name in leftovers)


@pytest.mark.os_agnostic
def test_a_directory_named_like_a_partial_file_is_no_leftover(tmp_path: Path) -> None:
    (tmp_path / "s.sdsnap.0123456789abcdef.partial").mkdir()
    writer = create_snapshot(tmp_path / "s.sdsnap", force=True)

    found = list(writer.leftover_partials())
    writer.abort()

    assert found == []


@pytest.mark.os_posix
def test_a_symlink_named_like_a_partial_file_is_no_leftover(tmp_path: Path) -> None:
    # Creating a symlink on Windows needs a privilege a test cannot assume.
    (tmp_path / "target").write_bytes(b"x")
    (tmp_path / "s.sdsnap.0123456789abcdef.partial").symlink_to(tmp_path / "target")
    writer = create_snapshot(tmp_path / "s.sdsnap", force=True)

    found = list(writer.leftover_partials())
    writer.abort()

    assert found == []


@pytest.mark.os_posix
def test_a_decomposed_spelling_of_the_output_counts_for_the_leftovers_and_the_own_file(tmp_path: Path) -> None:
    # POSIX: the test renames the writer's open partial file, which Windows refuses.
    nfc, nfd = "caf" + chr(0xE9), "cafe" + chr(0x301)
    if not decomposed_names_survive(tmp_path):
        pytest.skip("this filesystem normalises file names")
    leftover = f"{nfd}.sdsnap.0123456789abcdef.partial"
    (tmp_path / leftover).write_bytes(b"x")
    writer = create_snapshot(tmp_path / f"{nfc}.sdsnap", force=True)
    # The listing of a normalising filesystem gives this run's own file back decomposed.
    own_as_listed = writer.partial_path.with_name(writer.partial_path.name.replace(nfc, nfd))
    writer.partial_path.rename(own_as_listed)

    found = sorted(path.name for path in writer.leftover_partials())
    own_as_listed.rename(writer.partial_path)
    writer.abort()

    assert found == [leftover]


def _lstat_folding(aliases: dict[Path, Path]) -> Callable[[Path], os.stat_result]:
    """An ``lstat`` that finds each alias's file under the alias, as a directory that ignores case does."""

    def lstat(path: Path) -> os.stat_result:
        return os.lstat(aliases.get(path, path))

    return lstat


#: A leftover of ``-o s.sdsnap`` as a run to ``-o S.sdsnap`` writes it, and one whose whole name
#: differs in case; on a directory that ignores case both are a partial file of ``s.sdsnap``.
_CASE_VARIANTS = ("S.sdsnap.0123456789abcdef.partial", "s.SDSNAP.0123456789ABCDEF.PARTIAL")


@pytest.mark.os_agnostic
@pytest.mark.parametrize("variant", _CASE_VARIANTS)
def test_a_leftover_differing_only_in_case_is_named_where_the_directory_ignores_case(
    tmp_path: Path, variant: str
) -> None:
    (tmp_path / variant).write_bytes(b"x")
    exact = tmp_path / "s.sdsnap.0123456789abcdef.partial"
    own = tmp_path / "s.sdsnap.fedcba9876543210.partial"

    found = list(other_partials(tmp_path / "s.sdsnap", own=own, lstat=_lstat_folding({exact: tmp_path / variant})))

    assert found == [tmp_path / variant]


@pytest.mark.os_agnostic
def test_a_case_variant_of_the_own_partial_file_is_never_named(tmp_path: Path) -> None:
    variant = tmp_path / "S.sdsnap.fedcba9876543210.partial"
    variant.write_bytes(b"x")
    own = tmp_path / "s.sdsnap.fedcba9876543210.partial"

    found = list(other_partials(tmp_path / "s.sdsnap", own=own, lstat=_lstat_folding({own: variant})))

    assert found == []


@pytest.mark.os_agnostic
def test_a_case_variant_that_is_another_file_than_the_exact_name_is_no_leftover(tmp_path: Path) -> None:
    if names_fold_case(tmp_path):
        pytest.skip("this filesystem cannot hold two names that differ only in case")
    exact = tmp_path / "s.sdsnap.0123456789abcdef.partial"
    exact.write_bytes(b"leftover")
    (tmp_path / "S.sdsnap.0123456789abcdef.partial").write_bytes(b"a user's file")
    own = tmp_path / "s.sdsnap.fedcba9876543210.partial"

    found = list(other_partials(tmp_path / "s.sdsnap", own=own))

    assert found == [exact]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("variant", _CASE_VARIANTS)
def test_the_writer_names_a_case_variant_leftover_only_where_the_directory_ignores_case(
    tmp_path: Path, variant: str
) -> None:
    # The real filesystem decides: named on NTFS and a default APFS volume, not on ext4.
    folds = names_fold_case(tmp_path)
    (tmp_path / variant).write_bytes(b"x")
    writer = create_snapshot(tmp_path / "s.sdsnap", force=True)

    found = [path.name for path in writer.leftover_partials()]
    writer.abort()

    assert found == ([variant] if folds else [])


@pytest.mark.os_posix
def test_a_fifo_named_like_a_partial_file_is_no_leftover(tmp_path: Path) -> None:
    # sysdelta writes its partial files as regular files; mkfifo is POSIX only.
    if sys.platform == "win32":  # narrows os.mkfifo for the type checker; the marker skips it there
        pytest.skip("Windows has no os.mkfifo")
    os.mkfifo(tmp_path / "s.sdsnap.0123456789abcdef.partial")
    os.mkfifo(tmp_path / "S.sdsnap.fedcba9876543210.partial")
    folded = _lstat_folding(
        {tmp_path / "s.sdsnap.fedcba9876543210.partial": tmp_path / "S.sdsnap.fedcba9876543210.partial"}
    )
    own = tmp_path / "s.sdsnap.1111111111111111.partial"

    found = list(other_partials(tmp_path / "s.sdsnap", own=own, lstat=folded))

    assert found == []


@pytest.mark.os_agnostic
def test_only_the_snapshot_file_exists_after_finish(tmp_path: Path) -> None:
    _snapshot(tmp_path / "s.sdsnap", (_root(), [_file("a")]))
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["s.sdsnap"]


@pytest.mark.os_agnostic
def test_abort_removes_the_partial_file_and_is_idempotent(tmp_path: Path) -> None:
    writer = create_snapshot(tmp_path / "s.sdsnap", force=False)
    writer.add_files(writer.add_root(_root()), [_file("a")])
    writer.abort()
    writer.abort()
    assert list(tmp_path.iterdir()) == []
    finished = create_snapshot(tmp_path / "t.sdsnap", force=False)
    finished.finish(_meta())
    finished.abort()
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["t.sdsnap"]


@pytest.mark.os_agnostic
def test_a_partial_file_of_another_run_is_left_alone(tmp_path: Path) -> None:
    # It may belong to a run that is still writing; a crash's leftover looks the same.
    other = tmp_path / ("s.sdsnap.0123456789abcdef" + PARTIAL_SUFFIX)
    other.write_bytes(b"another run")
    _snapshot(tmp_path / "s.sdsnap", (_root(), [_file("a")]))
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["s.sdsnap", other.name]
    assert other.read_bytes() == b"another run"


@pytest.mark.os_agnostic
def test_an_existing_output_is_refused_without_force(tmp_path: Path) -> None:
    output = tmp_path / "s.sdsnap"
    output.write_bytes(b"keep me")
    with pytest.raises(OutputExistsError) as caught:
        create_snapshot(output, force=False)
    assert str(output) in str(caught.value)
    assert output.read_bytes() == b"keep me"
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["s.sdsnap"]


@pytest.mark.os_agnostic
def test_force_replaces_an_existing_output(tmp_path: Path) -> None:
    output = tmp_path / "s.sdsnap"
    output.write_bytes(b"old")
    writer = create_snapshot(output, force=True)
    writer.add_files(writer.add_root(_root()), [_file("a")])
    assert output.read_bytes() == b"old"
    writer.finish(_meta())
    with open_snapshot(output) as reader:
        assert [record.rel_path for _, record in reader.files()] == ["a"]


@pytest.mark.os_agnostic
def test_an_output_that_appears_while_the_snapshot_is_written_is_refused_without_force(tmp_path: Path) -> None:
    # The check before the walk cannot see a file that another program or run creates later:
    # finish must not replace it either.
    output = tmp_path / "s.sdsnap"
    writer = create_snapshot(output, force=False)
    writer.add_files(writer.add_root(_root()), [_file("a")])
    output.write_bytes(b"appeared meanwhile")
    with pytest.raises(OutputExistsError, match="--force") as caught:
        writer.finish(_meta())
    writer.abort()
    assert str(output) in str(caught.value)
    assert output.read_bytes() == b"appeared meanwhile"
    kept = _kept_partial(output)
    assert f"the finished snapshot is kept as {kept}" in str(caught.value)
    with open_snapshot(kept) as reader:
        assert [record.rel_path for _, record in reader.files()] == ["a"]


def _kept_partial(output: Path) -> Path:
    """The one partial file of *output* in its directory; the output itself is the only other entry."""
    names = sorted(entry.name for entry in output.parent.iterdir())
    partials = [name for name in names if partial_owner(name) == output.name]
    assert len(partials) == 1, names
    assert names == sorted([output.name, partials[0]])
    return output.with_name(partials[0])


@pytest.mark.os_agnostic
def test_a_failed_rename_with_force_keeps_the_finished_snapshot_and_names_it(tmp_path: Path) -> None:
    # A directory at the output cannot be replaced by a file on any platform; the rename fails
    # after the snapshot is complete, as a Windows rename over an output open elsewhere does.
    output = tmp_path / "s.sdsnap"
    writer = create_snapshot(output, force=True)
    writer.add_files(writer.add_root(_root()), [_file("a")])
    output.mkdir()
    with pytest.raises(StoreAccessError, match="cannot put the snapshot in place") as caught:
        writer.finish(_meta())
    writer.abort()
    kept = _kept_partial(output)
    assert f"the finished snapshot is kept as {kept}" in str(caught.value)
    with open_snapshot(kept) as reader:
        assert [record.rel_path for _, record in reader.files()] == ["a"]


@pytest.mark.os_windows
def test_a_rename_over_an_output_open_elsewhere_keeps_the_finished_snapshot(tmp_path: Path) -> None:
    # F13: Python opens a file without FILE_SHARE_DELETE on Windows, so the rename over it is refused.
    output = tmp_path / "s.sdsnap"
    output.write_bytes(b"old")
    writer = create_snapshot(output, force=True)
    writer.add_files(writer.add_root(_root()), [_file("a")])
    with output.open("rb"), pytest.raises(StoreAccessError, match="cannot put the snapshot in place") as caught:
        writer.finish(_meta())
    writer.abort()
    assert output.read_bytes() == b"old"
    kept = _kept_partial(output)
    assert f"the finished snapshot is kept as {kept}" in str(caught.value)
    with open_snapshot(kept) as reader:
        assert [record.rel_path for _, record in reader.files()] == ["a"]


@pytest.mark.os_agnostic
def test_force_replaces_an_output_that_appears_while_the_snapshot_is_written(tmp_path: Path) -> None:
    output = tmp_path / "s.sdsnap"
    writer = create_snapshot(output, force=True)
    writer.add_files(writer.add_root(_root()), [_file("a")])
    output.write_bytes(b"appeared meanwhile")
    writer.finish(_meta())
    with open_snapshot(output) as reader:
        assert [record.rel_path for _, record in reader.files()] == ["a"]
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["s.sdsnap"]


@pytest.mark.os_agnostic
def test_a_text_file_is_not_a_snapshot(tmp_path: Path) -> None:
    path = tmp_path / "notes.sdsnap"
    path.write_text("this is plain text, not a database\n" * 50, encoding="utf-8")
    with pytest.raises(StoreFormatError) as caught:
        open_snapshot(path)
    assert str(path) in str(caught.value)


@pytest.mark.os_agnostic
def test_a_sqlite_file_of_another_application_is_not_a_snapshot(tmp_path: Path) -> None:
    path = tmp_path / "other.db"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE t (x INTEGER)")
    connection.commit()
    connection.close()
    with pytest.raises(StoreFormatError) as caught:
        open_snapshot(path)
    assert not isinstance(caught.value, SchemaVersionError)
    assert str(path) in str(caught.value)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("version", "advice"),
    [
        (1, "take the snapshot again"),
        (2, "take the snapshot again"),
        (3, "take the snapshot again"),
        (5, "upgrade sysdelta to read it"),
        (99, "upgrade sysdelta to read it"),
    ],
)
def test_an_unknown_schema_version_is_refused(tmp_path: Path, version: int, advice: str) -> None:
    """Only the written schema is read; the message says what to do about an older or newer file."""
    path = _snapshot(tmp_path / "s.sdsnap", (_root(), [_file("a")]))
    connection = sqlite3.connect(path)
    connection.execute(f"PRAGMA user_version = {version}")
    connection.commit()
    connection.close()
    with pytest.raises(SchemaVersionError) as caught:
        open_snapshot(path)
    assert str(caught.value) == (
        f"{path}: snapshot schema version {version} is not supported (this release reads version 4); {advice}"
    )


@pytest.mark.os_agnostic
def test_a_missing_store_is_a_store_access_error(tmp_path: Path) -> None:
    path = tmp_path / "absent.sdsnap"
    with pytest.raises(StoreAccessError) as caught:
        open_snapshot(path)
    assert str(path) in str(caught.value)
    assert isinstance(caught.value.__cause__, sqlite3.Error)


@pytest.mark.os_agnostic
def test_the_reader_does_not_modify_the_file(tmp_path: Path) -> None:
    path = _snapshot(tmp_path / "s.sdsnap", (_root(), [_file("a"), _file("b")]), (_root("z"), [_file("c")]))
    before = _sha256(path)
    with open_snapshot(path) as reader:
        assert len(list(reader.files())) == 3
        assert len(list(reader.root_files(2))) == 1
        assert len(reader.roots()) == 2
    assert _sha256(path) == before
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["s.sdsnap"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("size", [2**63, -(2**63) - 1])
def test_a_value_sqlite_cannot_bind_is_a_store_access_error(tmp_path: Path, size: int) -> None:
    writer = create_snapshot(tmp_path / "s.sdsnap", force=False)
    root_id = writer.add_root(_root())
    # A size, not a time: a time beyond 64 bits is stored with its exact value beside the column.
    record = FileRecord(rel_path="a", kind=EntryKind.FILE, size=size)
    try:
        with pytest.raises(StoreAccessError, match="cannot access the store") as caught:
            writer.add_files(root_id, [record])
    finally:
        writer.abort()
    assert isinstance(caught.value.__cause__, OverflowError)


def _labels(path: Path) -> list[str]:
    with open_snapshot(path) as reader:
        return [stored.info.label for stored in reader.roots()]


@pytest.mark.os_agnostic
def test_two_writers_of_one_output_each_put_their_own_file_in_place(tmp_path: Path) -> None:
    output = tmp_path / "s.sdsnap"
    first = create_snapshot(output, force=True)
    second = create_snapshot(output, force=True)

    first.add_root(_root("first"))
    first.finish(_meta())
    assert _labels(output) == ["first"]
    second.add_root(_root("second"))
    second.finish(_meta())

    assert _labels(output) == ["second"]
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["s.sdsnap"]


@pytest.mark.os_agnostic
def test_aborting_one_writer_leaves_another_writers_file_alone(tmp_path: Path) -> None:
    output = tmp_path / "s.sdsnap"
    first = create_snapshot(output, force=True)
    second = create_snapshot(output, force=True)

    second.abort()
    first.add_root(_root("first"))
    first.finish(_meta())

    assert _labels(output) == ["first"]
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["s.sdsnap"]


@pytest.mark.os_posix
def test_a_partial_file_is_private_and_writable_whatever_the_umask(tmp_path: Path) -> None:
    old_umask = os.umask(0o277)
    try:
        partial = create_partial(tmp_path / "s.sdsnap")
    finally:
        os.umask(old_umask)
    assert stat.S_IMODE(partial.stat().st_mode) == 0o600
    assert partial.read_bytes() == b""
    assert partial.parent == tmp_path


@pytest.mark.os_agnostic
def test_each_partial_file_has_its_own_name(tmp_path: Path) -> None:
    names = {create_partial(tmp_path / "s.sdsnap").name for _ in range(20)}
    assert len(names) == 20
    assert sorted(entry.name for entry in tmp_path.iterdir()) == sorted(names)


def _stored_texts(path: Path) -> dict[str, str | None]:
    """The kept text of every stored entry, read straight from the ``files`` table."""
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        texts: dict[str, str | None] = dict(connection.execute("SELECT rel_path, text_content FROM files"))
        return texts
    finally:
        connection.close()


@pytest.mark.os_agnostic
def test_the_readers_do_not_load_kept_text(tmp_path: Path) -> None:
    """diff, show and export never use kept text, so reading a store leaves it on disk."""
    kept = FileRecord(rel_path="kept.txt", kind=EntryKind.FILE, size=5, text_content="hello")
    path = _snapshot(tmp_path / "s.sdsnap", (_root(), [kept]))
    with open_snapshot(path) as reader:
        every_root = [record.text_content for _label, record in reader.files()]
        one_label = [record.text_content for _label, record in reader.files("data")]
        one_root = [record.text_content for _key, record in reader.root_files(1)]
    assert (every_root, one_label, one_root) == ([None], [None], [None])
    assert _stored_texts(path) == {"kept.txt": "hello"}


@pytest.mark.os_agnostic
def test_an_interrupt_while_creating_the_store_leaves_no_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ctrl-C between creating the partial file and the schema being written leaves nothing behind."""

    def interrupted(*_args: object, **_kwargs: object) -> sqlite3.Connection:
        raise KeyboardInterrupt

    # sqlite3.connect is the external edge the store opens through; there is no seam inside it.
    monkeypatch.setattr(sqlite3, "connect", interrupted)
    with pytest.raises(KeyboardInterrupt):
        create_snapshot(tmp_path / "s.sdsnap", force=False)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.os_posix
@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="root deletes in a read-only directory; POSIX modes only"
)
def test_abort_does_not_raise_when_the_partial_file_cannot_be_deleted(tmp_path: Path) -> None:
    """abort runs while another error propagates; a failing delete must not replace that error."""
    folder = tmp_path / "out"
    folder.mkdir()
    writer = create_snapshot(folder / "s.sdsnap", force=False)
    folder.chmod(0o500)
    try:
        writer.abort()
    finally:
        folder.chmod(0o700)
    assert [entry.name for entry in folder.iterdir()] == [writer.partial_path.name]


@pytest.mark.os_agnostic
def test_times_beyond_64_bits_are_read_back_exactly(tmp_path: Path) -> None:
    # Every time field, each beyond the signed 64-bit range, both directions and far from the bound.
    record = FileRecord(
        rel_path="a", kind=EntryKind.FILE, mtime_ns=2**63, ctime_ns=10**22, atime_ns=-(2**63) - 1, birth_ns=-(10**22)
    )
    path = _snapshot(tmp_path / "s.sdsnap", (_root(), [record, _file("b")]))
    stored = dict(_stored(path))
    assert stored["a"] == record
    assert (stored["b"].mtime_ns, stored["b"].atime_ns) == (None, None)


@pytest.mark.os_agnostic
def test_a_time_beyond_64_bits_is_stored_as_the_nearest_bound_with_its_exact_value_beside_it(tmp_path: Path) -> None:
    record = FileRecord(rel_path="a", kind=EntryKind.FILE, mtime_ns=2**63, atime_ns=-(2**63) - 1, ctime_ns=5)
    path = _snapshot(tmp_path / "s.sdsnap", (_root(), [record, _file("b")]))
    connection = sqlite3.connect(path)
    try:
        selected = connection.execute("SELECT rel_path, mtime_ns, atime_ns, ctime_ns, exact_times FROM files")
        rows = {rel_path: (mtime, atime, ctime, exact) for rel_path, mtime, atime, ctime, exact in selected}
    finally:
        connection.close()
    assert rows["a"][:3] == (2**63 - 1, -(2**63), 5)
    assert json.loads(rows["a"][3]) == {"atime_ns": str(-(2**63) - 1), "mtime_ns": str(2**63)}
    assert rows["b"] == (None, None, None, None)


_VALID_OPTIONS: dict[str, object] = {
    "max_hash_size": None,
    "keep_text_under": None,
    "one_file_system": False,
    "signatures": False,
    "excludes": [],
    "system": False,
}


def _set_options(path: Path, text: str) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute("UPDATE meta SET value = ? WHERE key = 'options'", (text,))
        connection.commit()
    finally:
        connection.close()


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ({**_VALID_OPTIONS, "max_hash_size": "big"}, "options.max_hash_size: expected an integer, found str"),
        ({**_VALID_OPTIONS, "keep_text_under": True}, "options.keep_text_under: expected an integer, found bool"),
        ({**_VALID_OPTIONS, "one_file_system": "yes"}, "options.one_file_system: expected true or false"),
        ({k: v for k, v in _VALID_OPTIONS.items() if k != "signatures"}, "options.signatures: expected true or false"),
        ({**_VALID_OPTIONS, "excludes": "*.tmp"}, "options.excludes: expected a JSON array"),
        ({**_VALID_OPTIONS, "excludes": [1]}, "options.excludes: expected text, found int"),
        ({**_VALID_OPTIONS, "system": None}, "options.system: expected true or false"),
    ],
)
def test_an_unreadable_option_is_refused_naming_it(tmp_path: Path, options: dict[str, object], reason: str) -> None:
    path = _snapshot(tmp_path / "s.sdsnap", (_root(), [_file("a")]))
    _set_options(path, json.dumps(options))

    with pytest.raises(StoreFormatError) as caught:
        open_snapshot(path)

    assert str(caught.value) == f"{path}: invalid snapshot metadata: {reason}"


@pytest.mark.os_agnostic
def test_options_that_are_no_json_are_refused_naming_the_entry(tmp_path: Path) -> None:
    path = _snapshot(tmp_path / "s.sdsnap", (_root(), [_file("a")]))
    _set_options(path, "not json")

    with pytest.raises(StoreFormatError) as caught:
        open_snapshot(path)

    assert str(caught.value).startswith(f"{path}: invalid snapshot metadata: options: Expecting value")


def _set_exact_times(path: Path, *, mtime_ns: int, exact_times: str) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute("UPDATE files SET mtime_ns = ?, exact_times = ?", (mtime_ns, exact_times))
        connection.commit()
    finally:
        connection.close()


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("mtime_ns", "exact_times", "reason"),
    [
        (2**63 - 1, "not json", "Expecting value"),
        (2**63 - 1, "[]", "not a non-empty JSON object"),
        (2**63 - 1, "{}", "not a non-empty JSON object"),
        (2**63 - 1, '{"size": "9223372036854775808"}', "not a time column"),
        (2**63 - 1, '{"mtime_ns": 9223372036854775808}', "no decimal integer text"),
        (2**63 - 1, '{"mtime_ns": "1e30"}', "no decimal integer text"),
        (2**63 - 1, '{"mtime_ns": "5"}', "fits its column"),
        (5, '{"mtime_ns": "9223372036854775808"}', "bound of its exact value"),
        (-(2**63), '{"mtime_ns": "9223372036854775808"}', "bound of its exact value"),
        (2**63 - 1, "[" * 600 + "]" * 600, "longer than 512"),
    ],
)
def test_a_malformed_exact_time_is_a_format_error(tmp_path: Path, mtime_ns: int, exact_times: str, reason: str) -> None:
    path = _snapshot(tmp_path / "s.sdsnap", (_root(), [_file("a")]))
    _set_exact_times(path, mtime_ns=mtime_ns, exact_times=exact_times)
    with open_snapshot(path) as reader:
        with pytest.raises(StoreFormatError, match=reason) as caught:
            list(reader.files())
        message = str(caught.value)
        # The traceback holds the suspended row generator; dropped while the reader is open, it
        # closes cleanly. Collected after the reader closed, it reports the closed database (a
        # defect of the reader's own, not of this test).
        caught.value.__traceback__ = None
        del caught
    assert str(path) in message


@pytest.mark.os_agnostic
@pytest.mark.parametrize("damage", ["zz", "6", b"\x01"], ids=["not-hex", "half-byte", "blob"])
def test_a_raw_name_that_is_not_hex_is_refused(tmp_path: Path, damage: str | bytes) -> None:
    path = _snapshot(tmp_path / "s.sdsnap", (_root(), [_file("a")]))
    connection = sqlite3.connect(path)
    connection.execute("UPDATE files SET name_key = ?", (damage,))
    connection.commit()
    connection.close()
    with open_snapshot(path) as reader, pytest.raises(StoreFormatError, match="invalid entry row"):
        list(reader.root_files(1))
