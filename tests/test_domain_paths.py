"""String-only path rules: keys, labels, display paths, sizes, root arguments, printable names."""

from __future__ import annotations

import re

import pytest

from sysdelta.domain.paths import (
    LABEL_PATTERN,
    absolute_key,
    default_label,
    display_path,
    is_filesystem_root,
    match_key,
    own_name_key,
    parse_root_argument,
    parse_size,
    partial_owner,
    printable,
    safe_text,
)


@pytest.mark.os_agnostic
def test_safe_text_escapes_a_lone_surrogate() -> None:
    assert safe_text(chr(0xDCFF) + "a") == "\\udcffa"


@pytest.mark.os_agnostic
def test_safe_text_returns_valid_text_unchanged() -> None:
    text = "caf" + chr(0xE9) + chr(0x1F600) + "\\x"
    assert safe_text(text) == text


@pytest.mark.os_agnostic
def test_match_key_folds_case_on_case_insensitive_roots() -> None:
    assert match_key("Dir/File.TXT", case_insensitive=True) == "dir/file.txt"


@pytest.mark.os_agnostic
def test_match_key_keeps_case_on_case_sensitive_roots() -> None:
    assert match_key("Dir/File.TXT", case_insensitive=False) == "Dir/File.TXT"


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("path", "case_insensitive", "expected"),
    [
        ("C:\\", True, "c:"),
        ("c:/", True, "c:"),
        ("/tmp/Tree/", False, "/tmp/Tree"),
        ("/", False, "/"),
    ],
)
def test_absolute_key(path: str, case_insensitive: bool, expected: str) -> None:
    assert absolute_key(path, case_insensitive=case_insensitive) == expected


@pytest.mark.os_agnostic
def test_default_label_agrees_for_both_drive_spellings() -> None:
    assert default_label("C:\\", case_insensitive=True) == default_label("c:/", case_insensitive=True)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("path", "case_insensitive"),
    [("C:\\", True), ("c:/", True), ("/tmp/Tree/", False), ("/", False)],
)
def test_default_label_equals_absolute_key(path: str, case_insensitive: bool) -> None:
    assert default_label(path, case_insensitive=case_insensitive) == absolute_key(
        path, case_insensitive=case_insensitive
    )


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/", True),
        ("C:", True),
        ("C:\\", True),
        ("c:/", True),
        ("/tmp", False),
        ("C:\\data", False),
        ("CD:", False),
        ("1:", False),
        ("", False),
    ],
)
def test_is_filesystem_root(path: str, expected: bool) -> None:
    assert is_filesystem_root(path) is expected


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("os_path", "rel_path", "expected"),
    [
        ("C:\\data", "a/b", "C:\\data\\a\\b"),
        ("C:\\", "a", "C:\\a"),
        ("/", "tmp/x", "/tmp/x"),
        ("/opt/t", "a", "/opt/t/a"),
        ("/opt/t", ".", "/opt/t"),
        ("C:\\data", ".", "C:\\data"),
    ],
)
def test_display_path(os_path: str, rel_path: str, expected: str) -> None:
    assert display_path(os_path, rel_path) == expected


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("text", "expected"),
    [("0", 0), ("10k", 10240), ("10K", 10240), ("1M", 1048576), ("2g", 2 * 1024**3), ("123", 123)],
)
def test_parse_size_accepts(text: str, expected: int) -> None:
    assert parse_size(text) == expected


@pytest.mark.os_agnostic
@pytest.mark.parametrize("text", ["", "1.5M", "-1", "1T", "M", " 1", "1\n", "1_0", chr(0x0662)])
def test_parse_size_refuses(text: str) -> None:
    with pytest.raises(ValueError, match=re.escape(repr(text))):
        parse_size(text)


@pytest.mark.os_agnostic
def test_parse_size_refuses_the_kelvin_sign_that_unicode_case_folding_turns_into_k() -> None:
    """U+212A KELVIN SIGN matches ``k`` case-insensitively without ``re.ASCII``; it is no K suffix."""
    text = "1" + chr(0x212A)
    with pytest.raises(ValueError, match=re.escape(repr(text))):
        parse_size(text)


@pytest.mark.os_agnostic
def test_label_pattern_is_the_pinned_pattern() -> None:
    assert LABEL_PATTERN == r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$"


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("win=/opt/img", ("win", "/opt/img")),
        ("/tmp/a=b", (None, "/tmp/a=b")),
        ("C:\\x=y", (None, "C:\\x=y")),
        ("./a=b", (None, "./a=b")),
        ("a=b", ("a", "b")),
        ("a=", (None, "a=")),
        ("=b", (None, "=b")),
        ("a=b=c", ("a", "b=c")),
        ("/opt/img", (None, "/opt/img")),
        ("a\n=b", (None, "a\n=b")),
        ("a" * 64 + "=b", ("a" * 64, "b")),
        ("a" * 65 + "=b", (None, "a" * 65 + "=b")),
    ],
)
def test_parse_root_argument(value: str, expected: tuple[str | None, str]) -> None:
    assert parse_root_argument(value) == expected


@pytest.mark.os_agnostic
def test_printable_escapes_control_characters() -> None:
    assert printable("a\x1b[31mb") == "a\\x1b[31mb"


@pytest.mark.os_agnostic
def test_printable_keeps_ordinary_text() -> None:
    assert printable("a b") == "a b"


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("char", "expected"),
    [("\x00", "\\x00"), ("\x1f", "\\x1f"), ("\x7f", "\\x7f"), (chr(0x80), "\\x80"), (chr(0x9F), "\\x9f")],
)
def test_printable_escapes_c0_del_and_c1(char: str, expected: str) -> None:
    assert printable(char) == expected


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "code", [0x061C, 0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0x2066, 0x2067, 0x2068, 0x2069]
)
def test_printable_escapes_what_turns_the_writing_direction(code: int) -> None:
    """Such a character shows ``exe.txt`` for a name that ends in ``txt.exe``."""
    assert printable(f"a{chr(code)}b") == f"a\\u{code:04x}b"


@pytest.mark.os_agnostic
@pytest.mark.parametrize("char", [chr(0x0628), chr(0x05D0), chr(0x200D), chr(0x202F), chr(0x206A)])
def test_printable_keeps_right_to_left_letters_and_the_neighbours_of_the_direction_ranges(char: str) -> None:
    assert printable(char) == char


@pytest.mark.os_agnostic
@pytest.mark.parametrize("char", [" ", "~", chr(0xA0), chr(0xE9), chr(0x1F600)])
def test_printable_keeps_characters_outside_the_control_ranges(char: str) -> None:
    assert printable(char) == char


#: A partial file token: exactly 16 lowercase hex digits.
_TOKEN = "0123456789abcdef"


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("name", "owner"),
    [
        (f"out.sdsnap.{_TOKEN}.partial", "out.sdsnap"),
        (f"/tmp/t/out.sdsnap.{_TOKEN}.partial", "/tmp/t/out.sdsnap"),
        (f"x.{_TOKEN}.partial", "x"),
    ],
)
def test_a_partial_name_gives_the_output_it_belongs_to(name: str, owner: str) -> None:
    assert partial_owner(name) == owner


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "name",
    [
        "out.sdsnap",
        "out.sdsnap.partial",
        f".{_TOKEN}.partial",
        f"out.sdsnap.{_TOKEN[:-1]}.partial",
        f"out.sdsnap.{_TOKEN}0.partial",
        f"out.sdsnap.{_TOKEN.upper()}.partial",
        f"out.sdsnap.{_TOKEN[:-1]}g.partial",
        f"out.sdsnap.{_TOKEN}.partial.bak",
        f"out.sdsnap.{_TOKEN}.PARTIAL",
        f"out.sdsnap.{_TOKEN}.partial\n",
        f"out.sdsnap-{_TOKEN}.partial",
        f"out.sdsnap.{_TOKEN[:-1]}{chr(0x0662)}.partial",
    ],
)
def test_a_name_that_is_not_exactly_a_partial_name_has_no_owner(name: str) -> None:
    assert partial_owner(name) is None


@pytest.mark.os_agnostic
def test_a_partial_of_a_partial_has_no_owner() -> None:
    # Only an output's partial is sysdelta's own; a partial file is never an output.
    assert partial_owner(f"out.sdsnap.{_TOKEN}.partial.{_TOKEN}.partial") is None


#: "cafe" with an acute e, composed (NFC) and decomposed (NFD): two spellings of one name.
_CAFE_NFC = "caf" + chr(0xE9)
_CAFE_NFD = "cafe" + chr(0x301)


@pytest.mark.os_agnostic
def test_the_own_name_key_is_the_same_for_composed_and_decomposed_spellings() -> None:
    assert own_name_key(_CAFE_NFD, case_insensitive=False) == own_name_key(_CAFE_NFC, case_insensitive=False)


@pytest.mark.os_agnostic
def test_the_own_name_key_folds_case_only_on_a_case_insensitive_root() -> None:
    upper_nfd = "CAFE" + chr(0x301)
    assert own_name_key(upper_nfd, case_insensitive=True) == own_name_key(_CAFE_NFC, case_insensitive=True)
    assert own_name_key(upper_nfd, case_insensitive=False) != own_name_key(_CAFE_NFC, case_insensitive=False)


@pytest.mark.os_agnostic
def test_the_own_name_key_keeps_different_names_apart() -> None:
    assert own_name_key("cafe", case_insensitive=True) != own_name_key(_CAFE_NFC, case_insensitive=True)
