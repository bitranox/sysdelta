"""The registry records, their names and their readable data."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from sysdelta.domain.enums import DiffCategory
from sysdelta.domain.registry import (
    RegistryKeyRecord,
    RegistryValueRecord,
    classify_key_pair,
    classify_value_pair,
    data_text,
    filetime_ns,
    join_key_path,
    registry_match_key,
    safe_name,
    type_name,
)

pytestmark = pytest.mark.os_agnostic

ESC = chr(0x241B)
SHARP_S = chr(0xDF)


_VALUE = RegistryValueRecord(key_no=0, name="v", reg_type=3, size=1, data=b"a", data_hash=b"h1")
_KEY = RegistryKeyRecord(key_no=0, path="A", last_write=5)


def _value(**fields: Any) -> RegistryValueRecord:
    return replace(_VALUE, **fields)


def _key(**fields: Any) -> RegistryKeyRecord:
    return replace(_KEY, **fields)


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("Run", "Run"),
        ("", ""),
        ("a/b", "a/b"),
        ("nul\x00name", f"nul{ESC}0000name"),
        ("\x01", f"{ESC}0001"),
        ("a" + chr(0xD800), f"a{ESC}d800"),
        (ESC, f"{ESC}241b"),
        ("tab\t", "tab\t"),
        (chr(0x1F600), chr(0x1F600)),
    ],
)
def test_a_name_is_escaped_only_where_it_must_be(raw: str, shown: str) -> None:
    assert safe_name(raw) == shown


def test_a_name_that_spells_an_escape_stays_apart_from_the_real_one() -> None:
    assert safe_name("\x00") != safe_name(f"{ESC}0000")


def test_a_backslash_is_escaped_in_a_key_name_and_kept_in_a_value_name() -> None:
    assert join_key_path("A", "b\\c") == f"A\\b{ESC}005cc"
    assert safe_name("C:\\dir") == "C:\\dir"


def test_the_first_key_below_the_root_has_no_leading_separator() -> None:
    assert join_key_path("", "A") == "A"


def test_match_keys_ignore_case_letter_by_letter() -> None:
    assert registry_match_key("Software\\\u00e4") == registry_match_key("SOFTWARE\\\u00c4")
    assert registry_match_key(SHARP_S) != registry_match_key("ss")


def test_everything_below_a_key_sorts_directly_after_it() -> None:
    paths = ["a b", "a", "a\\z", "a!", "a\\b\\c", "a-", "a\\b"]
    ordered = sorted(paths, key=registry_match_key)
    assert ordered[:4] == ["a", "a\\b", "a\\b\\c", "a\\z"]


def _utf16(text: str) -> bytes:
    return text.encode("utf-16-le", "surrogatepass")


@pytest.mark.parametrize(
    ("reg_type", "data", "shown"),
    [
        (1, _utf16("abc\0"), "abc"),
        (2, _utf16("%PATH%\0"), "%PATH%"),
        (6, _utf16("\\Registry\\Machine"), "\\Registry\\Machine"),
        (1, _utf16("abc"), "hex:610062006300"),
        (1, b"", "hex:"),
        (1, _utf16("a\0hidden\0"), "hex:" + _utf16("a\0hidden\0").hex()),
        (1, b"x\0y", "hex:780079"),
        (1, _utf16(chr(0xD800) + "\0"), "hex:00d80000"),
        (4, b"\x2a\0\0\0", "42"),
        (4, b"\x2a\0", "hex:2a00"),
        (5, b"\0\0\0\x2a", "42"),
        (11, b"\xff" * 8, "18446744073709551615"),
        (7, _utf16("a\0b c\0\0"), '["a", "b c"]'),
        (7, _utf16("\0"), "[]"),
        (7, _utf16("a\0"), "hex:61000000"),
        (3, b"\x01\xff", "hex:01ff"),
        (0x200000, b"\x01", "hex:01"),
    ],
)
def test_data_is_shown_readable_only_when_that_is_exact(reg_type: int, data: bytes, shown: str) -> None:
    assert data_text(reg_type, data) == shown


def test_text_that_looks_like_hex_is_shown_as_hex() -> None:
    data = _utf16("hex:01\0")
    assert data_text(1, data) == "hex:" + data.hex()


def test_data_that_was_not_kept_has_no_text() -> None:
    assert data_text(3, None) is None


def test_type_names() -> None:
    assert [type_name(number) for number in (0, 1, 4, 5, 7, 11, 12, 0xFFFFFFFF)] == [
        "REG_NONE",
        "REG_SZ",
        "REG_DWORD",
        "REG_DWORD_BIG_ENDIAN",
        "REG_MULTI_SZ",
        "REG_QWORD",
        "0xc",
        "0xffffffff",
    ]


def test_a_windows_time_becomes_nanoseconds_since_1970() -> None:
    assert filetime_ns(116444736000000000) == 0
    assert filetime_ns(116444736000000001) == 100


@pytest.mark.parametrize(
    ("old", "new", "same_write", "category", "changed"),
    [
        (_value(), _value(data_hash=b"h2"), False, DiffCategory.MODIFIED, ("data",)),
        (_value(), _value(data_hash=b"h2"), True, DiffCategory.SILENT, ("data",)),
        (_value(), _value(data_hash=b"h2", reg_type=1, size=2), False, DiffCategory.MODIFIED, ("data", "size", "type")),
        (_value(), _value(reg_type=1), False, DiffCategory.TYPE_CHANGED, ("type",)),
        (_value(), _value(name="V"), False, DiffCategory.METADATA, ("name",)),
        (None, _value(), False, DiffCategory.ADDED, ()),
        (_value(), None, False, DiffCategory.DELETED, ()),
    ],
)
def test_value_changes(
    old: RegistryValueRecord | None,
    new: RegistryValueRecord | None,
    same_write: bool,
    category: DiffCategory,
    changed: tuple[str, ...],
) -> None:
    result = classify_value_pair(old, new, same_last_write=same_write)
    assert result is not None
    assert (result.category, result.changed, result.noise) == (category, changed, False)


def test_equal_values_are_no_change_even_when_one_side_kept_no_data() -> None:
    assert classify_value_pair(_value(), _value(data=None, key_no=9), same_last_write=False) is None


@pytest.mark.parametrize(
    ("old", "new", "category", "changed", "noise"),
    [
        (_key(), _key(last_write=6), DiffCategory.METADATA, ("mtime_ns",), True),
        (_key(), _key(last_write=6, path="a"), DiffCategory.METADATA, ("mtime_ns", "name"), False),
        (_key(), _key(error="denied", unread=True, last_write=None), DiffCategory.METADATA, ("error",), False),
        (None, _key(), DiffCategory.ADDED, (), False),
        (_key(), None, DiffCategory.DELETED, (), False),
    ],
)
def test_key_changes(
    old: RegistryKeyRecord | None,
    new: RegistryKeyRecord | None,
    category: DiffCategory,
    changed: tuple[str, ...],
    noise: bool,
) -> None:
    result = classify_key_pair(old, new)
    assert result is not None
    assert (result.category, result.changed, result.noise) == (category, changed, noise)


def test_a_parent_renamed_in_case_is_not_the_child_s_change() -> None:
    assert classify_key_pair(_key(path="A\\x"), _key(path="a\\x")) is None


def test_two_keys_unread_for_the_same_reason_are_no_change() -> None:
    denied = _key(error="denied", unread=True, last_write=None)
    assert classify_key_pair(denied, denied) is None


def test_a_pair_of_nothing_is_a_programming_error() -> None:
    with pytest.raises(ValueError, match="missing"):
        classify_key_pair(None, None)
    with pytest.raises(ValueError, match="missing"):
        classify_value_pair(None, None, same_last_write=False)
