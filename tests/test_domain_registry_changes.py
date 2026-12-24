"""Pairing the registry rows of two snapshots."""

from __future__ import annotations

import pytest

from sysdelta.domain.registry import RegistryKeyRecord, RegistryValueRecord
from sysdelta.domain.registry_changes import RegistryRow, registry_changes, row_order

pytestmark = pytest.mark.os_agnostic


def _key(path: str, *, last_write: int | None = 1, unread: bool = False, damaged: bool = False) -> RegistryRow:
    error = "denied" if unread else "damaged" if damaged else None
    record = RegistryKeyRecord(key_no=0, path=path, last_write=last_write, error=error, unread=unread)
    return RegistryRow(path=path, record=record)


def _value(path: str, name: str, data: bytes = b"a") -> RegistryRow:
    record = RegistryValueRecord(key_no=0, name=name, reg_type=3, size=len(data), data=data, data_hash=data)
    return RegistryRow(path=path, record=record)


def _changes(old: list[RegistryRow], new: list[RegistryRow]) -> list[str]:
    found = registry_changes(sorted(old, key=row_order), sorted(new, key=row_order))
    lines: list[str] = []
    for change in found:
        row = change.new or change.old
        assert row is not None
        name = f" {row.record.name!r}" if isinstance(row.record, RegistryValueRecord) else ""
        noise = " noise" if change.classification.noise else ""
        lines.append(f"{change.classification.category.value} {row.path}{name}{noise}")
    return lines


def test_equal_snapshots_have_no_changes() -> None:
    rows = [_key(""), _value("", ""), _key("A"), _value("A", "x")]
    assert _changes(rows, rows) == []


def test_a_new_key_comes_with_its_values() -> None:
    old = [_key("")]
    new = [_key(""), _key("A"), _value("A", ""), _value("A", "x"), _key("A\\B")]
    assert _changes(old, new) == ["added A", "added A ''", "added A 'x'", "added A\\B"]


def test_a_changed_value_is_modified_when_its_key_was_written() -> None:
    old = [_key("A"), _value("A", "x")]
    new = [_key("A", last_write=2), _value("A", "x", b"b")]
    assert _changes(old, new) == ["metadata A noise", "modified A 'x'"]


def test_a_changed_value_is_silent_when_its_key_was_not_written() -> None:
    assert _changes([_key("A"), _value("A", "x")], [_key("A"), _value("A", "x", b"b")]) == ["silent A 'x'"]


def test_two_unknown_last_writes_do_not_read_as_unchanged() -> None:
    old = [_key("A", last_write=None), _value("A", "x")]
    new = [_key("A", last_write=None), _value("A", "x", b"b")]
    assert _changes(old, new) == ["modified A 'x'"]


def test_names_pair_without_case() -> None:
    old = [_key("Soft"), _value("Soft", "Val"), _key("Soft\\Sub")]
    new = [_key("SOFT"), _value("SOFT", "Val"), _key("SOFT\\Sub")]
    assert _changes(old, new) == ["metadata SOFT"]


def test_nothing_below_a_key_that_could_not_be_read_is_reported() -> None:
    old = [_key("A"), _value("A", "x"), _key("A\\B"), _value("A\\B", "y"), _key("A b"), _key("Ab")]
    new = [_key("A", last_write=None, unread=True)]
    assert _changes(old, new) == ["metadata A", "deleted A b", "deleted Ab"]
    assert _changes(new, old) == ["metadata A", "added A b", "added Ab"]


def test_an_entry_lost_to_damage_is_not_reported_as_deleted_or_added() -> None:
    whole = [_key("A"), _value("A", "x"), _value("A", "y"), _key("A\\B"), _value("A\\B", "z"), _key("C")]
    damaged = [_key("A", damaged=True), _value("A", "x"), _key("C")]
    assert _changes(whole, damaged) == ["metadata A"]
    assert _changes(damaged, whole) == ["metadata A"]


def test_what_both_sides_read_below_a_damaged_key_is_still_compared() -> None:
    old = [_key("A"), _value("A", "x"), _key("A\\B"), _value("A\\B", "z")]
    new = [_key("A", damaged=True, last_write=2), _value("A", "x", b"b"), _key("A\\B"), _value("A\\B", "z", b"b")]
    assert _changes(old, new) == ["metadata A", "modified A 'x'", "silent A\\B 'z'"]


def test_an_entry_missing_on_the_side_that_was_read_whole_is_reported() -> None:
    damaged = [_key("A", damaged=True), _value("A", "x"), _key("A\\B"), _value("A\\B", "z")]
    whole = [_key("A")]
    assert _changes(damaged, whole) == ["metadata A", "deleted A 'x'", "deleted A\\B", "deleted A\\B 'z'"]
    assert _changes(whole, damaged) == ["metadata A", "added A 'x'", "added A\\B", "added A\\B 'z'"]


def test_a_damaged_key_below_another_does_not_end_what_is_unknown() -> None:
    old = [_key("A"), _key("A\\B"), _key("A\\C"), _key("D")]
    new = [_key("A", damaged=True), _key("A\\B", damaged=True)]
    assert _changes(old, new) == ["metadata A", "metadata A\\B", "deleted D"]


def test_a_deletion_in_a_whole_key_below_a_damaged_one_is_reported() -> None:
    whole = [
        _key(""),
        _value("", "r"),
        _key("A"),
        _key("A\\B"),
        _value("A\\B", "x"),
        _value("A\\B", "y"),
        _key("A\\B\\C"),
    ]
    damaged = [_key("", damaged=True), _key("A"), _key("A\\B"), _value("A\\B", "y")]
    assert _changes(whole, damaged) == ["metadata ", "deleted A\\B 'x'", "deleted A\\B\\C"]
    assert _changes(damaged, whole) == ["metadata ", "added A\\B 'x'", "added A\\B\\C"]


def test_what_follows_a_whole_key_is_unknown_again_in_the_damaged_one_around_it() -> None:
    whole = [_key("A"), _key("A\\B"), _key("A\\C"), _value("A\\C", "x"), _key("A\\C\\D"), _key("E")]
    damaged = [_key("A", damaged=True), _key("A\\B")]
    assert _changes(whole, damaged) == ["metadata A", "deleted E"]
    assert _changes(damaged, whole) == ["metadata A", "added E"]


def test_everything_is_unknown_when_the_root_key_could_not_be_read() -> None:
    old = [_key(""), _value("", "x"), _key("A"), _value("A", "y")]
    assert _changes(old, [_key("", last_write=None, unread=True)]) == ["metadata "]


def test_two_keys_of_one_name_pair_in_order() -> None:
    rows = [_key("A"), _key("A"), _value("A", "x"), _value("A", "x")]
    assert _changes(rows, rows) == []
    assert _changes(rows, [_key("A"), _value("A", "x")]) == ["deleted A", "deleted A 'x'"]


def test_values_come_before_subkeys_whatever_their_names() -> None:
    rows = [_key("A"), _key("A\\A"), _value("A", "z"), _value("A", "")]
    assert _changes([], rows) == ["added A", "added A ''", "added A 'z'", "added A\\A"]


def test_the_root_key_s_values_and_subkeys_follow_it() -> None:
    rows = [_key(""), _key("\u0002"), _value("", "z"), _key("A")]
    assert _changes([], rows) == ["added ", "added  'z'", "added \u0002", "added A"]
