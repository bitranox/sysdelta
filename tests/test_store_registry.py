"""The registry tables of a snapshot store."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

import pytest

from sysdelta.adapters.store.snapshot import create_snapshot, open_snapshot
from sysdelta.domain.enums import HashAlgorithm, SourceKind
from sysdelta.domain.errors import StoreFormatError
from sysdelta.domain.records import RootInfo, SnapshotMeta, SnapshotOptions
from sysdelta.domain.registry import RegistryKeyFailure, RegistryKeyRecord, RegistryValueRecord
from sysdelta.domain.registry_changes import registry_changes, row_order

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from sysdelta.domain.registry import RegistryItem

pytestmark = pytest.mark.os_agnostic


def _key(number: int, path: str, *, last_write: int | None = 1) -> RegistryKeyRecord:
    return RegistryKeyRecord(key_no=number, path=path, last_write=last_write)


def _value(number: int, name: str, data: bytes = b"1", *, reg_type: int = 3) -> RegistryValueRecord:
    return RegistryValueRecord(
        key_no=number, name=name, reg_type=reg_type, size=len(data), data=data, data_hash=b"#" + data
    )


def _store(path: Path, *roots: Sequence[RegistryItem]) -> Path:
    writer = create_snapshot(path, force=False)
    for number, items in enumerate(roots):
        info = RootInfo(
            label=f"R{number}",
            source_kind=SourceKind.HIVE,
            os_path="/tmp/x",
            fs_type=None,
            case_insensitive=True,
            capabilities=frozenset(),
        )
        root_id = writer.add_root(info)
        for item in items:
            writer.add_registry_items(root_id, [item])
    writer.finish(
        SnapshotMeta(
            tool_version="1",
            host="h",
            os="linux",
            os_release="1",
            started_utc="a",
            finished_utc="b",
            hash_algorithm=HashAlgorithm.SHA256,
            options=SnapshotOptions(),
            self_paths=(),
            atime_policy="x",
        )
    )
    return path


def _names(path: Path, root_id: int = 1) -> list[tuple[str, str | None]]:
    with open_snapshot(path) as reader:
        rows = list(reader.registry_rows(root_id))
    assert rows == sorted(rows, key=row_order)
    return [(row.path, row.record.name if isinstance(row.record, RegistryValueRecord) else None) for row in rows]


def test_the_rows_come_in_the_order_the_comparison_needs(tmp_path: Path) -> None:
    items = [
        _key(0, ""),
        _value(0, "z"),
        _value(0, "B"),
        _key(1, "b"),
        _key(2, "a c"),
        _value(2, ""),
        _key(3, "A"),
        _value(3, "v"),
        _key(4, "A\\d"),
    ]
    assert _names(_store(tmp_path / "s", items)) == [
        ("", None),
        ("", "B"),
        ("", "z"),
        ("A", None),
        ("A", "v"),
        ("A\\d", None),
        ("a c", None),
        ("a c", ""),
        ("b", None),
    ]


def test_every_field_survives(tmp_path: Path) -> None:
    big = RegistryValueRecord(key_no=0, name="n", reg_type=2**32 - 1, size=2**31, data=None, data_hash=b"\0" * 32)
    items = [_key(0, "", last_write=2**64 - 1), big, _value(0, "o", b"\0\xff"), _key(1, "K", last_write=None)]
    path = _store(tmp_path / "s", items)
    with open_snapshot(path) as reader:
        records = [row.record for row in reader.registry_rows(1)]
        (root,) = reader.roots()
    assert [getattr(record, "last_write", None) for record in records] == [2**64 - 1, None, None, None]
    values = [record for record in records if isinstance(record, RegistryValueRecord)]
    assert [(value.reg_type, value.size, value.data, value.data_hash) for value in values] == [
        (2**32 - 1, 2**31, None, b"\0" * 32),
        (3, 2, b"\0\xff", b"#\0\xff"),
    ]
    assert (root.entries, root.errors) == (4, 0)


def test_the_first_error_of_a_key_stays_and_unread_is_kept(tmp_path: Path) -> None:
    items = [
        _key(0, ""),
        RegistryKeyFailure(key_no=0, error="First", unread=True),
        RegistryKeyFailure(key_no=0, error="Second", unread=False),
    ]
    with open_snapshot(_store(tmp_path / "s", items)) as reader:
        (row,) = reader.registry_rows(1)
        (root,) = reader.roots()
    assert row.record == RegistryKeyRecord(key_no=1, path="", last_write=1, error="First", unread=True)
    assert (root.entries, root.errors) == (1, 1)


def test_the_roots_do_not_mix(tmp_path: Path) -> None:
    path = _store(tmp_path / "s", [_key(0, "a"), _value(0, "x"), _key(1, "b")], [_key(0, "c"), _value(0, "y")])
    assert _names(path, 1) == [("a", None), ("a", "x"), ("b", None)]
    assert _names(path, 2) == [("c", None), ("c", "y")]


def test_two_keys_and_two_values_of_one_name_are_all_kept(tmp_path: Path) -> None:
    items = [
        _key(0, "K"),
        _value(0, "v", b"1"),
        _value(0, "v", b"2"),
        _key(1, "K"),
        _value(1, "a", b"3"),
        _key(2, "k"),
        _value(2, "v", b"4"),
    ]
    path = _store(tmp_path / "s", items)
    assert _names(path) == [("K", None), ("K", None), ("k", None), ("K", "a"), ("K", "v"), ("K", "v"), ("k", "v")]
    with open_snapshot(path) as old, open_snapshot(path) as new:
        assert list(registry_changes(old.registry_rows(1), new.registry_rows(1))) == []


@pytest.mark.parametrize(
    "damage",
    [
        "UPDATE registry_keys SET match_key = 'other'",
        "UPDATE registry_keys SET path = x'00', match_key = ''",
        "UPDATE registry_keys SET last_write = 'soon'",
        "UPDATE registry_values SET reg_type = -1",
        "UPDATE registry_values SET size = 'big'",
        "UPDATE registry_values SET data_hash = 'text'",
        "UPDATE registry_values SET match_key = 'other'",
    ],
)
def test_a_row_with_an_impossible_value_is_refused(tmp_path: Path, damage: str) -> None:
    path = _store(tmp_path / "s", [_key(0, "K"), _value(0, "v")])
    with sqlite3.connect(path) as connection:
        connection.execute(damage)
    connection.close()
    with open_snapshot(path) as reader, pytest.raises(StoreFormatError, match="invalid registry row"):
        list(reader.registry_rows(1))


def test_a_key_of_a_root_that_does_not_exist_is_refused(tmp_path: Path) -> None:
    path = _store(tmp_path / "s", [_key(0, "K")])
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE registry_keys SET root_id = 7")
    connection.close()
    with open_snapshot(path) as reader, pytest.raises(StoreFormatError, match="root_id 7 has no roots row"):
        reader.roots()
