"""The keys under which paths of a Process Monitor log and changes of a diff meet."""

from __future__ import annotations

import pytest

from sysdelta.domain.enums import DiffCategory, SubjectKind
from sysdelta.domain.paths import match_key
from sysdelta.domain.procmon_paths import (
    ChangeRow,
    Subject,
    ancestors,
    event_subject,
    is_at_or_below,
    is_beyond_bounds,
    kind_of_operation,
    moved_path,
    row_subjects,
    shown_sid,
    user_sids,
)
from sysdelta.domain.registry import join_key_path, safe_name

pytestmark = pytest.mark.os_agnostic

FILE, KEY, VALUE = SubjectKind.FILE, SubjectKind.KEY, SubjectKind.VALUE

SID = "S-1-5-21-1-2-3-1001"
OTHER_SID = "S-1-5-21-1-2-3-1002"
ESC = chr(0x241B)
U_UMLAUT = chr(0xFC)
SHARP_S = chr(0xDF)


def key_of(kind: SubjectKind, path: str) -> str:
    return event_subject(kind, path).subject.key


def file_row(path: str, *, old_path: str | None = None) -> ChangeRow:
    return ChangeRow(
        change_id=1,
        root="C:",
        path=path,
        value_name=None,
        category=DiffCategory.MODIFIED,
        noise=False,
        volatile=False,
        changed=(),
        is_registry=False,
        old_path=old_path,
    )


def registry_row(path: str, value_name: str | None = None) -> ChangeRow:
    return ChangeRow(
        change_id=1,
        root="HKLM\\SOFTWARE",
        path=path,
        value_name=value_name,
        category=DiffCategory.ADDED,
        noise=False,
        volatile=False,
        changed=(),
        is_registry=True,
        old_path=None,
    )


def row_keys(row: ChangeRow, *, user_sid: str | None = None) -> list[str]:
    return [found.subject.key for found in row_subjects(row, user_sid=user_sid)]


@pytest.mark.parametrize(
    ("path", "key"),
    [
        ("C:\\Work\\A.TXT", "c:\x01work\x01a.txt"),
        ("c:/work/a.txt", "c:\x01work\x01a.txt"),
        ("\\??\\C:\\w\\l.txt", "c:\x01w\x01l.txt"),
        ("\\\\?\\C:\\w\\l.txt", "c:\x01w\x01l.txt"),
        ("C:\\", "c:"),
        ("C:", "c:"),
        ("C:\\w\\", "c:\x01w"),
        ("\\\\server\\share\\a", "\x01\x01server\x01share\x01a"),
        ("\\??\\UNC\\server\\share\\a", "\x01\x01server\x01share\x01a"),
        ("\\\\?\\UNC\\server\\share\\a", "\x01\x01server\x01share\x01a"),
        ("\\??\\unc\\Server\\share", "\x01\x01server\x01share"),
        ("C:\\UNC\\a", "c:\x01unc\x01a"),
        ("\\??\\C:\\UNC\\a", "c:\x01unc\x01a"),
        ("\\\\UNC\\share\\a", "\x01\x01unc\x01share\x01a"),
        ("UNC\\a", "unc\x01a"),
        ("\\??\\UNCLE\\a", "uncle\x01a"),
        ("", ""),
    ],
)
def test_a_file_has_one_key_however_it_is_written(path: str, key: str) -> None:
    assert event_subject(FILE, path) == (Subject(FILE, key), False)


@pytest.mark.parametrize(
    ("path", "key"),
    [
        ("C:\\w\\a.txt:s", "c:\x01w\x01a.txt"),
        ("C:\\w\\a.txt:s:$DATA", "c:\x01w\x01a.txt"),
        ("\\??\\C:\\w\\a.txt:s", "c:\x01w\x01a.txt"),
        ("C:\\w:s", "c:\x01w"),
        ("\\\\server\\share\\a:s", "\x01\x01server\x01share\x01a"),
        ("\\??\\UNC\\server\\share\\a:s", "\x01\x01server\x01share\x01a"),
    ],
)
def test_a_stream_belongs_to_its_file(path: str, key: str) -> None:
    assert event_subject(FILE, path) == (Subject(FILE, key), True)


def test_the_unnamed_stream_is_the_file_itself() -> None:
    assert event_subject(FILE, "C:\\w\\a.txt::$DATA") == (Subject(FILE, "c:\x01w\x01a.txt"), False)


@pytest.mark.parametrize(
    ("path", "key"),
    [
        ("HKLM\\Software\\App", "HKLM\x01SOFTWARE\x01APP"),
        ("HKCR\\.txt", "HKLM\x01SOFTWARE\x01CLASSES\x01.TXT"),
        ("HKCR", "HKLM\x01SOFTWARE\x01CLASSES"),
        ("HKCC\\Software", "HKLM\x01SYSTEM\x01CURRENTCONTROLSET\x01HARDWARE PROFILES\x01CURRENT\x01SOFTWARE"),
        ("HKU\\S-1-5-18\\Software", "HKU\x01.DEFAULT\x01SOFTWARE"),
        ("HKU\\S-1-5-180", "HKU\x01S-1-5-180"),
        ("HKU\\.DEFAULT\\Software", "HKU\x01.DEFAULT\x01SOFTWARE"),
        ("HKCU\\Software", "HKCU\x01SOFTWARE"),
        ("HKLM\\System\\CurrentControlSet\\Services", "HKLM\x01SYSTEM\x01CURRENTCONTROLSET\x01SERVICES"),
        ("HKCRX\\a", "HKCRX\x01A"),
    ],
)
@pytest.mark.parametrize("kind", [KEY, VALUE])
def test_a_registry_path_has_the_name_the_diff_knows(kind: SubjectKind, path: str, key: str) -> None:
    assert event_subject(kind, path) == (Subject(kind, key), False)


def test_a_registry_path_keeps_a_colon_and_a_last_backslash() -> None:
    assert event_subject(VALUE, "HKCU\\App\\a:b\\") == (Subject(VALUE, "HKCU\x01APP\x01A:B\x01"), False)


@pytest.mark.parametrize(
    ("path", "value_name", "shown"),
    [
        ("HKLM\\SOFTWARE\\App", "back\\slash", "HKLM\\SOFTWARE\\App\\back\\slash"),
        ("HKLM\\SOFTWARE\\App", "", "HKLM\\SOFTWARE\\App\\(Default)"),
        ("HKLM\\SOFTWARE\\App", "Name", "HKLM\\Software\\app\\NAME"),
        ("HKLM\\SOFTWARE\\Classes\\.txt", "v", "HKCR\\.txt\\v"),
        ("HKU\\.DEFAULT\\App", "v", "HKU\\S-1-5-18\\App\\v"),
        ("HKLM\\SOFTWARE\\" + U_UMLAUT, SHARP_S, "HKLM\\SOFTWARE\\" + U_UMLAUT.upper() + "\\" + SHARP_S),
    ],
)
def test_a_value_meets_its_event(path: str, value_name: str, shown: str) -> None:
    event = event_subject(VALUE, shown).subject
    found = row_subjects(registry_row(path, value_name), user_sid=None)
    assert [name.subject for name in found] == [event]
    assert [name.value_key for name in found] == [Subject(KEY, key_of(KEY, path))]


@pytest.mark.parametrize("name", ["a\0b", "a\x01b", "a" + chr(0xD800), "a" + ESC + "b"])
def test_a_name_no_store_can_hold_meets_its_event(name: str) -> None:
    key_path = "HKLM\\SOFTWARE\\" + join_key_path("App", name)
    assert row_keys(registry_row(key_path)) == [key_of(KEY, "HKLM\\SOFTWARE\\App\\" + name)]
    assert row_keys(registry_row("HKLM\\SOFTWARE\\App", safe_name(name))) == [
        key_of(VALUE, "HKLM\\SOFTWARE\\App\\" + name)
    ]


def test_a_value_name_with_a_backslash_can_share_its_key() -> None:
    """A log joins key and value name with a backslash, so it cannot tell these two apart either."""
    deep, flat = registry_row("HKCU\\a\\b", "c"), registry_row("HKCU\\a", "b\\c")
    assert row_keys(deep) == row_keys(flat)
    deep_name, flat_name = (row_subjects(row, user_sid=None)[0] for row in (deep, flat))
    assert deep_name.value_key != flat_name.value_key


def test_a_key_is_no_value_and_lies_in_none() -> None:
    assert row_subjects(registry_row("HKLM\\SOFTWARE\\App"), user_sid=None) == (
        (Subject(KEY, "HKLM\x01SOFTWARE\x01APP"), None),
    )


@pytest.mark.parametrize("name", ["a.txt", U_UMLAUT + ".txt", SHARP_S + ".txt", "a" + chr(0xDC80)])
def test_a_file_change_meets_its_event(name: str) -> None:
    row = file_row("c:/Work/" + name)
    assert row_subjects(row, user_sid=None) == ((event_subject(FILE, "C:\\work\\" + name).subject, None),)


def test_a_file_name_folds_case_as_the_diff_pairs_files() -> None:
    assert key_of(FILE, "C:\\" + SHARP_S) == "c:\x01" + match_key(SHARP_S, case_insensitive=True)


def test_a_renamed_file_has_both_names() -> None:
    row = file_row("C:\\work\\b.txt", old_path="C:\\work\\a.txt")
    assert row_keys(row) == ["c:\x01work\x01b.txt", "c:\x01work\x01a.txt"]


def test_a_file_whose_name_only_changed_case_has_one_name() -> None:
    assert row_keys(file_row("C:\\work\\A.txt", old_path="C:\\work\\a.txt")) == ["c:\x01work\x01a.txt"]


@pytest.mark.parametrize(
    ("path", "tail"), [("HKLM\\SYSTEM\\ControlSet002\\Services", "\x01SERVICES"), ("HKLM\\SYSTEM\\ControlSet002", "")]
)
def test_a_control_set_can_be_the_current_one(path: str, tail: str) -> None:
    keys = ["HKLM\x01SYSTEM\x01CONTROLSET002" + tail, "HKLM\x01SYSTEM\x01CURRENTCONTROLSET" + tail]
    assert row_keys(registry_row(path)) == keys
    values = row_subjects(registry_row(path, "v"), user_sid=None)
    assert values == tuple((Subject(VALUE, key + "\x01V"), Subject(KEY, key)) for key in keys)


@pytest.mark.parametrize(
    "path",
    [
        "HKLM\\SYSTEM\\ControlSet0021",
        "HKLM\\SYSTEM\\ControlSet001\n",
        "HKLM\\SYSTEM\\Setup",
        "HKLM\\SOFTWARE\\ControlSet001",
    ],
)
def test_no_other_key_is_a_control_set(path: str) -> None:
    assert len(row_keys(registry_row(path))) == 1


def test_a_hardware_profile_meets_its_short_name() -> None:
    path = "HKLM\\SYSTEM\\ControlSet001\\Hardware Profiles\\Current\\Software"
    assert key_of(KEY, "HKCC\\Software") in row_keys(registry_row(path))


@pytest.mark.parametrize(
    ("path", "shown"),
    [
        (f"HKU\\{SID}\\Software\\App", "HKCU\\Software\\App"),
        (f"HKU\\{SID}", "HKCU"),
        (f"HKU\\{SID}_Classes\\.txt", "HKCU\\Software\\Classes\\.txt"),
        (f"HKU\\{SID}_Classes", "HKCU\\Software\\Classes"),
    ],
)
def test_the_hive_of_the_running_user_has_a_second_name(path: str, shown: str) -> None:
    row = registry_row(path)
    assert row_keys(row, user_sid=SID) == [key_of(KEY, path), key_of(KEY, shown)]
    assert row_keys(row, user_sid=SID.lower()) == row_keys(row, user_sid=SID)
    assert row_keys(row, user_sid=OTHER_SID) == [key_of(KEY, path)]
    assert row_keys(row) == [key_of(KEY, path)]


def test_a_value_of_the_running_user_lies_in_the_key_of_the_same_name() -> None:
    found = row_subjects(registry_row(f"HKU\\{SID}\\App", "v"), user_sid=SID)
    assert [(name.subject.key, name.value_key) for name in found] == [
        (f"HKU\x01{SID}\x01APP\x01V", Subject(KEY, f"HKU\x01{SID}\x01APP")),
        ("HKCU\x01APP\x01V", Subject(KEY, "HKCU\x01APP")),
    ]


def test_a_user_whose_number_only_begins_the_same_is_another() -> None:
    assert len(row_keys(registry_row(f"HKU\\{SID}1\\App"), user_sid=SID)) == 1


@pytest.mark.parametrize(
    ("kind", "old", "new", "expected"),
    [
        (FILE, "C:\\w\\a.txt", "C:\\x\\b.txt", "C:\\x\\b.txt"),
        (FILE, "C:\\w\\a.txt", "\\??\\C:\\x\\b.txt", "\\??\\C:\\x\\b.txt"),
        (FILE, "C:\\w\\a.txt", "\\\\server\\share\\b", "\\\\server\\share\\b"),
        (FILE, "C:\\w\\a.txt", "b.txt", "C:\\w\\b.txt"),
        (FILE, "C:\\w\\a.txt", "HKLM.txt", "C:\\w\\HKLM.txt"),
        (FILE, "C:\\w\\a.txt", ":s", "C:\\w\\a.txt:s"),
        (FILE, "C:\\w\\a.txt:s", ":t", "C:\\w\\a.txt:t"),
        (FILE, "\\??\\C:\\w\\a.txt", ":s", "C:\\w\\a.txt:s"),
        (FILE, "a.txt", ":s", "a.txt:s"),
        (KEY, "HKCU\\Software\\Old", ":s", "HKCU\\Software\\:s"),
        (KEY, "HKCU\\Software\\Old", "New", "HKCU\\Software\\New"),
        (KEY, "HKCU\\Software\\Old", "HKCU\\Software\\New", "HKCU\\Software\\New"),
        *((KEY, "HKCU\\Software\\Old", root, root) for root in ("HKLM", "HKCU", "HKU", "HKCR", "HKCC")),
        (KEY, "HKCU\\Software\\Old", "HKU\\.DEFAULT\\New", "HKU\\.DEFAULT\\New"),
        (KEY, "HKCU\\Software\\Old", "HKfoo", "HKCU\\Software\\HKfoo"),
        (KEY, "HKCU\\Software\\Old", "HKLMfoo", "HKCU\\Software\\HKLMfoo"),
        (KEY, "HKCU\\Software\\Old", "HKLM\n", "HKCU\\Software\\HKLM\n"),
        (FILE, "a.txt", "b.txt", "b.txt"),
    ],
)
def test_a_new_name_is_complete_or_stands_beside_the_old_one(
    kind: SubjectKind, old: str, new: str, expected: str
) -> None:
    assert moved_path(kind, old, new) == expected


def test_what_windows_allows_is_within_the_bounds() -> None:
    # Keys can lie 512 deep, a value adds one, and HKCC stands for four keys below HKLM.
    value = key_of(VALUE, "HKCC\\" + "\\".join(["k"] * 511) + "\\v")
    # A name has at most 255 characters and a path 32,767.
    file = key_of(FILE, "C:\\" + "\\".join(["n" * 255] * 127) + "\\" + "n" * 252)

    assert len(file) == 32_767
    assert not is_beyond_bounds(value)
    assert not is_beyond_bounds(file)


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("a" + "\x01a" * 519, False),
        ("a" + "\x01a" * 520, True),
        ("\x01" * 520, True),
        ("a" * 32_767, False),
        ("a" * 32_768, True),
    ],
)
def test_a_path_beyond_a_bound_is_told(key: str, expected: bool) -> None:
    assert is_beyond_bounds(key) is expected


@pytest.mark.parametrize(
    ("key", "expected"),
    [("c:\x01a\x01b", ["c:\x01a", "c:"]), ("c:", []), ("", []), ("\x01tmp\x01x", ["\x01tmp"])],
)
def test_ancestors_come_nearest_first_without_the_key(key: str, expected: list[str]) -> None:
    assert list(ancestors(key)) == expected


@pytest.mark.parametrize(
    ("key", "expected"),
    [("c:\x01a", True), ("c:\x01a\x01b", True), ("c:\x01ab", False), ("c:", False), ("c:\x01b\x01a", False)],
)
def test_only_the_key_and_what_lies_below_it_is_below(key: str, expected: bool) -> None:
    assert is_at_or_below(key, "c:\x01a") is expected


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("CreateFile", FILE),
        ("SetSecurityFile", FILE),
        ("RegOpenKey", KEY),
        ("RegSetKeySecurity", KEY),
        ("RegQueryMultipleValueKey", KEY),
        ("RegSetValue", VALUE),
        ("RegDeleteValue", VALUE),
        ("RegQueryValue", VALUE),
    ],
)
def test_the_operation_tells_what_its_path_names(name: str, kind: SubjectKind) -> None:
    assert kind_of_operation(name) is kind


def test_the_users_of_a_diff_are_its_user_hives() -> None:
    labels = [
        "C:",
        "HKLM\\SOFTWARE",
        "HKU\\.DEFAULT",
        "HKU\\S-1-5-18",
        "HKU\\S-1-5-19",
        "HKU\\S-1-5-20",
        f"HKU\\{OTHER_SID}_Classes",
        f"HKU\\{SID}",
        f"HKU\\{SID}_Classes",
        f"hku\\{SID.lower()}",
        "HKU\\S-1-12-1-1-2-3-4",
        f"HKU\\{OTHER_SID}\\Software",
        f"HKU\\{OTHER_SID}\n",
    ]
    assert user_sids(labels) == (SID, "S-1-12-1-1-2-3-4")


@pytest.mark.parametrize(
    ("path", "sid"),
    [
        (f"HKU\\{SID}\\Software", SID),
        (f"HKU\\{SID}", SID),
        (f"HKU\\{SID}_Classes\\.txt", SID),
        ("HKU\\S-1-5-18\\Software", None),
        ("HKU\\.DEFAULT\\Software", None),
        ("HKCU\\Software", None),
        (f"C:\\HKU\\{SID}", None),
        (f"HKU\\{SID}x", None),
    ],
)
def test_a_path_shows_the_user_whose_hive_it_names(path: str, sid: str | None) -> None:
    assert shown_sid(path) == sid
