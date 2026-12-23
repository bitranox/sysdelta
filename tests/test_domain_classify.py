"""Diff classification of one entry pair, the self rule and the summary counts."""

from __future__ import annotations

from dataclasses import replace

import pytest

from sysdelta.domain.classify import (
    CAPABILITY_FIELDS,
    Classification,
    OwnNames,
    classify_pair,
    explains_as_self,
    summarise,
)
from sysdelta.domain.enums import Capability, DiffCategory, EntryKind, HashState, IncludeGroup, OwnRole
from sysdelta.domain.records import FileRecord, OwnEntry

NO_CAPABILITIES: frozenset[Capability] = frozenset()
NO_GROUPS: frozenset[IncludeGroup] = frozenset()


def rec(**overrides: object) -> FileRecord:
    """Return a hashed regular file, with *overrides* applied."""
    base = FileRecord(
        rel_path="a/file.txt",
        kind=EntryKind.FILE,
        size=10,
        mode=0o100644,
        mtime_ns=1_000,
        ctime_ns=1_000,
        atime_ns=1_000,
        hash_state=HashState.HASHED,
        content_hash="aa",
    )
    return replace(base, **overrides)


#: The path a name with one undecodable byte is stored under, and also a valid name of its own.
ESCAPED = "a/x\\xff"


def _unread(rel_path: str = "a/file.txt", error: str = "PermissionError") -> FileRecord:
    """Return the row of an entry that could not be read at all."""
    return FileRecord(rel_path=rel_path, kind=EntryKind.OTHER, error=error)


def classify(
    old: FileRecord | None,
    new: FileRecord | None,
    *,
    comparable: frozenset[Capability] = NO_CAPABILITIES,
    hashes_comparable: bool = True,
    same_folder: bool = True,
) -> Classification | None:
    return classify_pair(
        old,
        new,
        comparable=comparable,
        hashes_comparable=hashes_comparable,
        same_folder=lambda _old, _new: same_folder,
    )


@pytest.mark.os_agnostic
def test_added_and_deleted_have_no_changed_fields() -> None:
    added = classify(None, rec())
    deleted = classify(rec(), None)
    assert added == Classification(category=DiffCategory.ADDED, changed=(), noise=False)
    assert deleted == Classification(category=DiffCategory.DELETED, changed=(), noise=False)


@pytest.mark.os_agnostic
def test_both_sides_missing_is_a_programming_error() -> None:
    with pytest.raises(ValueError, match="both sides"):
        classify(None, None)


@pytest.mark.os_agnostic
def test_a_kind_change_wins_over_every_other_difference() -> None:
    old = rec()
    new = rec(kind=EntryKind.DIR, size=None, mtime_ns=2_000, hash_state=HashState.NOT_APPLICABLE)
    result = classify(old, new)
    assert result == Classification(category=DiffCategory.TYPE_CHANGED, changed=("kind",), noise=False)


@pytest.mark.os_agnostic
def test_content_change_with_new_mtime_is_modified() -> None:
    result = classify(rec(), rec(content_hash="bb", mtime_ns=2_000))
    assert result == Classification(category=DiffCategory.MODIFIED, changed=("content_hash", "mtime_ns"), noise=False)


@pytest.mark.os_agnostic
def test_content_change_with_the_same_mtime_is_silent() -> None:
    result = classify(rec(), rec(content_hash="bb"))
    assert result == Classification(category=DiffCategory.SILENT, changed=("content_hash",), noise=False)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("old_mtime", "new_mtime"),
    [(None, None), (None, 1_000), (1_000, None)],
    ids=["both-unknown", "old-unknown", "new-unknown"],
)
def test_content_change_with_an_unknown_mtime_is_modified_not_silent(
    old_mtime: int | None, new_mtime: int | None
) -> None:
    """An mtime stored as NULL (out of range) says nothing, so it cannot make a change silent."""
    result = classify(rec(mtime_ns=old_mtime), rec(content_hash="bb", mtime_ns=new_mtime))
    assert result is not None
    assert result.category is DiffCategory.MODIFIED


@pytest.mark.os_agnostic
def test_a_size_change_alone_counts_as_content() -> None:
    old = rec(hash_state=HashState.DISABLED, content_hash=None)
    new = rec(hash_state=HashState.DISABLED, content_hash=None, size=11)
    result = classify(old, new)
    assert result == Classification(category=DiffCategory.SILENT, changed=("size",), noise=False)


@pytest.mark.os_agnostic
def test_hashes_are_ignored_when_not_comparable() -> None:
    assert classify(rec(), rec(content_hash="bb"), hashes_comparable=False) is None


@pytest.mark.os_agnostic
def test_a_hash_is_ignored_when_one_side_was_not_hashed() -> None:
    new = rec(hash_state=HashState.SKIPPED_SIZE, content_hash="bb")
    assert classify(rec(), new) is None


@pytest.mark.os_agnostic
def test_an_mtime_change_alone_is_metadata_and_not_noise() -> None:
    result = classify(rec(), rec(mtime_ns=2_000))
    assert result == Classification(category=DiffCategory.METADATA, changed=("mtime_ns",), noise=False)


@pytest.mark.os_agnostic
def test_an_atime_change_alone_is_noise() -> None:
    result = classify(rec(), rec(atime_ns=2_000))
    assert result == Classification(category=DiffCategory.METADATA, changed=("atime_ns",), noise=True)


@pytest.mark.os_agnostic
def test_atime_plus_ctime_is_not_noise() -> None:
    result = classify(rec(), rec(atime_ns=2_000, ctime_ns=2_000), comparable=frozenset({Capability.CTIME}))
    assert result == Classification(category=DiffCategory.METADATA, changed=("atime_ns", "ctime_ns"), noise=False)


@pytest.mark.os_agnostic
def test_a_field_outside_the_comparable_set_is_never_a_change() -> None:
    old = rec()
    new = rec(mode=0o100600)
    assert classify(old, new) is None
    result = classify(old, new, comparable=frozenset({Capability.MODE}))
    assert result == Classification(category=DiffCategory.METADATA, changed=("mode",), noise=False)


@pytest.mark.os_agnostic
def test_every_capability_field_is_compared_when_comparable() -> None:
    old = rec(
        uid=1,
        gid=1,
        owner="o",
        group="g",
        file_id="1",
        nlink=1,
        win_attributes=1,
        reparse_tag=1,
        birth_ns=1,
        acl_hash="x",
        signature="s",
    )
    new = rec(
        mode=0o100600,
        uid=2,
        gid=2,
        owner="p",
        group="h",
        ctime_ns=2_000,
        file_id="2",
        nlink=2,
        win_attributes=2,
        reparse_tag=2,
        birth_ns=2,
        acl_hash="y",
        signature="t",
    )
    result = classify(old, new, comparable=frozenset(Capability))
    expected = tuple(sorted(name for names in _all_capability_fields() for name in names))
    assert result == Classification(category=DiffCategory.METADATA, changed=expected, noise=False)
    assert classify(old, new) is None


def _all_capability_fields() -> list[tuple[str, ...]]:
    assert set(CAPABILITY_FIELDS) == set(Capability)
    return list(CAPABILITY_FIELDS.values())


@pytest.mark.os_agnostic
def test_a_symlink_retarget_is_content() -> None:
    old = FileRecord(rel_path="l", kind=EntryKind.SYMLINK, link_target="/tmp/a", mtime_ns=1)
    new = FileRecord(rel_path="l", kind=EntryKind.SYMLINK, link_target="/tmp/b", mtime_ns=2)
    result = classify(old, new)
    assert result == Classification(category=DiffCategory.MODIFIED, changed=("link_target", "mtime_ns"), noise=False)


@pytest.mark.os_agnostic
def test_identical_records_are_unchanged() -> None:
    assert classify(rec(), rec(), comparable=frozenset(Capability)) is None


@pytest.mark.os_agnostic
def test_fields_that_are_never_compared_do_not_count() -> None:
    new = rec(rel_path="A/file.txt", acl_text="u::rw-", text_content="x")
    assert classify(rec(), new, comparable=frozenset(Capability)) is None


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("old", "new", "changed"),
    [
        (rec(), rec(rel_path="a/FILE.txt"), ("name",)),
        (rec(), rec(rel_path="A/FILE.txt"), ("name",)),
        (rec(), rec(rel_path="a/FILE.txt", atime_ns=5), ("atime_ns", "name")),
        (rec(rel_path=ESCAPED), rec(rel_path=ESCAPED, name_key=b"a/x\xff".hex()), ("name",)),
        (
            rec(rel_path=ESCAPED, name_key=b"a/x\xff".hex()),
            rec(rel_path="A/X\\xff", name_key=b"A/X\xff".hex()),
            ("name",),
        ),
        (_unread(), _unread(rel_path="A/FILE.TXT"), ("name",)),
        (_unread(), rec(rel_path="A/FILE.TXT"), ("error", "name")),
    ],
    ids=["file", "file-and-folder", "atime-too", "escaped-to-one-path", "undecodable", "unread", "unread-then-read"],
)
def test_a_name_that_changed_only_in_case_is_metadata_and_never_noise(
    old: FileRecord, new: FileRecord, changed: tuple[str, ...]
) -> None:
    result = classify(old, new)
    assert result == Classification(category=DiffCategory.METADATA, changed=changed, noise=False)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("old", "new"),
    [
        (rec(), rec(rel_path="A/file.txt")),
        (rec(rel_path="A/x\\xff", name_key=b"A/x\xff".hex()), rec(rel_path="a/x\\xff", name_key=b"a/x\xff".hex())),
        (_unread(), _unread(rel_path="A/file.txt")),
    ],
    ids=["text", "undecodable", "unread"],
)
def test_an_entry_below_a_renamed_folder_is_unchanged(old: FileRecord, new: FileRecord) -> None:
    assert classify(old, new, comparable=frozenset(Capability)) is None


@pytest.mark.os_agnostic
def test_a_renamed_entry_keeps_the_category_of_what_else_changed() -> None:
    renamed = rec(rel_path="a/FILE.txt", content_hash="bb", mtime_ns=2_000)
    folder = FileRecord(rel_path="a/FILE.txt", kind=EntryKind.DIR)
    assert classify(rec(), renamed) == Classification(
        category=DiffCategory.MODIFIED, changed=("content_hash", "mtime_ns", "name"), noise=False
    )
    assert classify(rec(), folder) == Classification(
        category=DiffCategory.TYPE_CHANGED, changed=("kind", "name"), noise=False
    )


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("rel_path", "old_id", "new_id", "category"),
    [
        ("a/FILE.txt", "1", "2", DiffCategory.MODIFIED),
        ("A/file.txt", "1", "2", DiffCategory.SILENT),
        ("a/FILE.txt", "1", "1", DiffCategory.SILENT),
        ("a/FILE.txt", None, None, DiffCategory.SILENT),
        ("a/FILE.txt", "1", None, DiffCategory.SILENT),
        ("a/file.txt", "1", "2", DiffCategory.SILENT),
    ],
    ids=["other-file", "same-name-below-renamed", "same-file", "no-ids", "one-id", "same-name-other-file"],
)
def test_silent_under_another_name_needs_what_can_be_the_same_file(
    rel_path: str, old_id: str | None, new_id: str | None, category: DiffCategory
) -> None:
    """Another file in the place of a case variant brings its own mtime; that is no sign of tampering."""
    result = classify(rec(file_id=old_id), rec(rel_path=rel_path, file_id=new_id, content_hash="bb"))
    assert result is not None
    assert result.category is category


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("old_id", "new_id", "category"),
    [
        ("1", "2", DiffCategory.MODIFIED),
        ("1", "1", DiffCategory.SILENT),
        (None, None, DiffCategory.SILENT),
        ("1", None, DiffCategory.SILENT),
    ],
)
def test_silent_in_another_folder_needs_what_can_be_the_same_file(
    old_id: str | None, new_id: str | None, category: DiffCategory
) -> None:
    replaced = rec(rel_path="A/file.txt", file_id=new_id, content_hash="bb")
    result = classify(rec(file_id=old_id), replaced, same_folder=False)
    assert result is not None
    assert result.category is category


@pytest.mark.os_agnostic
def test_a_changed_error_is_metadata() -> None:
    result = classify(rec(error=None), rec(error="PermissionError"))
    assert result == Classification(category=DiffCategory.METADATA, changed=("error",), noise=False)


def _metadata(*changed: str) -> Classification:
    return Classification(category=DiffCategory.METADATA, changed=changed, noise=False)


OWN = OwnNames(files=frozenset({b"out/run.sdsnap"}), folders=frozenset({b"out"}))
LEFTOVER = "out/run.sdsnap.0123456789abcdef.partial"
ADDED = Classification(category=DiffCategory.ADDED, changed=(), noise=False)


def entry(kind: EntryKind, rel_path: str = "out", *, error: str | None = None) -> FileRecord:
    """A record of *kind*, as the walker stores one (a placeholder has kind other and an error)."""
    return FileRecord(rel_path=rel_path, kind=kind, error=error)


def self_row(old: FileRecord | None, new: FileRecord | None, classification: Classification = ADDED) -> bool:
    """Whether the row of *old* and *new* is explained by the output ``out/run.sdsnap``."""
    return explains_as_self(old=old, new=new, classification=classification, own=OWN)


DIRECTORY = entry(EntryKind.DIR)
REGULAR = entry(EntryKind.FILE)
OWN_FILE = entry(EntryKind.FILE, "out/run.sdsnap")
LEFTOVER_FILE = entry(EntryKind.FILE, LEFTOVER)
LEFTOVER_DIRECTORY = entry(EntryKind.DIR, LEFTOVER)
LEFTOVER_PLACEHOLDER = entry(EntryKind.OTHER, LEFTOVER, error="FileNotFoundError")


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("old", "new"), [(None, OWN_FILE), (OWN_FILE, None), (OWN_FILE, OWN_FILE)])
def test_a_self_path_is_explained_as_self(old: FileRecord | None, new: FileRecord | None) -> None:
    assert self_row(old, new)


@pytest.mark.os_agnostic
def test_a_row_is_self_only_when_every_side_is_an_own_entry() -> None:
    users = entry(EntryKind.FILE, "out/RUN.sdsnap")

    assert not self_row(None, users)
    assert not self_row(users, OWN_FILE, _metadata("name"))
    assert not self_row(OWN_FILE, users, _metadata("name"))


@pytest.mark.os_agnostic
def test_the_parent_directory_of_a_self_path_is_self_when_only_its_times_changed() -> None:
    times = _metadata("atime_ns", "ctime_ns", "mtime_ns")
    assert self_row(DIRECTORY, DIRECTORY, times)
    assert not self_row(REGULAR, REGULAR, times)
    assert not self_row(
        DIRECTORY, DIRECTORY, Classification(category=DiffCategory.MODIFIED, changed=("mtime_ns",), noise=False)
    )
    assert not self_row(None, DIRECTORY)


@pytest.mark.os_agnostic
def test_a_folder_below_a_renamed_one_is_self_only_when_both_names_are_own() -> None:
    times = _metadata("mtime_ns")
    old, new = entry(EntryKind.DIR, "Top/out"), entry(EntryKind.DIR, "top/out")

    assert not explains_as_self(old=old, new=new, classification=times, own=OwnNames(folders=frozenset({b"Top/out"})))
    both = OwnNames(folders=frozenset({b"Top/out", b"top/out"}))
    assert explains_as_self(old=old, new=new, classification=times, own=both)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("field", ["mode", "name"])
def test_a_parent_directory_with_a_mode_change_is_not_self(field: str) -> None:
    assert not self_row(DIRECTORY, DIRECTORY, _metadata("mtime_ns", field))


@pytest.mark.os_agnostic
def test_a_file_beside_a_self_path_is_not_self() -> None:
    assert not self_row(None, entry(EntryKind.FILE, "out/other.txt"))
    root = entry(EntryKind.DIR, ".")
    assert not self_row(root, root, _metadata("mtime_ns"))


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("old", "new"),
    [
        (None, LEFTOVER_FILE),
        (LEFTOVER_FILE, None),
        (LEFTOVER_FILE, LEFTOVER_FILE),
        (None, LEFTOVER_PLACEHOLDER),
        (LEFTOVER_FILE, LEFTOVER_PLACEHOLDER),
    ],
    ids=["added", "deleted", "changed", "vanished-while-walked", "vanished-in-the-new-walk"],
)
def test_a_partial_file_of_a_self_path_is_self(old: FileRecord | None, new: FileRecord | None) -> None:
    # A run that stopped leaves <output>.<16 hex>.partial beside its output; one that vanished
    # while it was walked is stored as an error placeholder of kind other.
    assert self_row(old, new)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("kind", [EntryKind.DIR, EntryKind.SYMLINK, EntryKind.OTHER])
def test_an_entry_named_like_a_partial_file_that_is_no_regular_file_is_not_self(kind: EntryKind) -> None:
    """A directory, a link, or a FIFO, socket or device (kind other without an error) is someone else's."""
    assert not self_row(None, entry(kind, LEFTOVER))
    assert not self_row(entry(kind, LEFTOVER), None)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("old", "new"),
    [
        (LEFTOVER_DIRECTORY, LEFTOVER_FILE),
        (LEFTOVER_FILE, LEFTOVER_DIRECTORY),
        (entry(EntryKind.OTHER, LEFTOVER), LEFTOVER_FILE),
        (LEFTOVER_DIRECTORY, LEFTOVER_PLACEHOLDER),
        (LEFTOVER_PLACEHOLDER, LEFTOVER_DIRECTORY),
    ],
    ids=["dir-to-file", "file-to-dir", "fifo-to-file", "dir-then-vanished", "vanished-then-dir"],
)
def test_a_partial_named_row_with_a_side_that_is_no_regular_file_is_not_self(old: FileRecord, new: FileRecord) -> None:
    """A row whose kind changed between the snapshots is no partial file of the tool."""
    type_changed = Classification(category=DiffCategory.TYPE_CHANGED, changed=("kind",), noise=False)
    assert not self_row(old, new, type_changed)
    assert not self_row(old, new, _metadata("error"))


@pytest.mark.os_agnostic
def test_explaining_a_pair_with_no_side_is_refused() -> None:
    with pytest.raises(ValueError, match="both sides are missing"):
        self_row(None, None)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "rel_path",
    [
        "out/run.sdsnap.0123456789abcde.partial",
        "out/other.sdsnap.0123456789abcdef.partial",
        "elsewhere/run.sdsnap.0123456789abcdef.partial",
        "out/RUN.sdsnap.0123456789abcdef.partial",
    ],
)
def test_a_name_that_is_not_a_partial_of_a_self_path_is_not_self(rel_path: str) -> None:
    assert not self_row(None, entry(EntryKind.FILE, rel_path))


@pytest.mark.os_agnostic
def test_own_names_that_are_not_valid_text_are_compared_by_their_bytes() -> None:
    raw = b"d\xff/run.sdsnap"
    own = OwnNames.of([OwnEntry(rel_path="d\\udcff/run.sdsnap", name_key=raw.hex(), role=OwnRole.FILE)])
    partial = raw + b".0123456789abcdef.partial"
    spelled = "d\\udcff/run.sdsnap"

    assert own.has_files(None, FileRecord(rel_path=spelled, name_key=raw.hex(), kind=EntryKind.FILE))
    assert own.has_files(None, FileRecord(rel_path="p", name_key=partial.hex(), kind=EntryKind.FILE))
    assert not own.has_files(None, FileRecord(rel_path=spelled, kind=EntryKind.FILE))


@pytest.mark.os_agnostic
def test_a_full_path_names_a_file_only_on_the_side_whose_root_holds_it() -> None:
    own = OwnNames(new_paths=frozenset({"out/run.sdsnap"}))
    output = FileRecord(rel_path="out/run.sdsnap", kind=EntryKind.FILE)

    assert own.has_files(None, output)
    assert not own.has_files(output, None)
    assert not own.has_files(output, output)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("kind", "error", "expected"),
    [
        (EntryKind.FILE, None, True),
        (EntryKind.OTHER, "FileNotFoundError", True),
        (EntryKind.OTHER, None, False),
        (EntryKind.DIR, None, False),
        (EntryKind.SYMLINK, None, False),
    ],
)
@pytest.mark.parametrize("tail", ["", ".0123456789abcdef.partial"])
def test_only_what_can_be_the_output_is_own_by_its_full_path(
    kind: EntryKind, error: str | None, expected: bool, tail: str
) -> None:
    own = OwnNames(new_paths=frozenset({"run.sdsnap"}))

    assert own.has_files(None, FileRecord(rel_path="run.sdsnap" + tail, kind=kind, error=error)) is expected


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("path", "folder", "expected"),
    [("out/run.sdsnap", "out", True), ("run.sdsnap", ".", True), ("out/run.sdsnap", ".", False), ("a/b/c", "a", False)],
)
def test_the_times_of_the_folder_of_an_output_known_by_its_full_path_are_self(
    path: str, folder: str, expected: bool
) -> None:
    times = Classification(category=DiffCategory.METADATA, changed=("mtime_ns",), noise=False)
    record = FileRecord(rel_path=folder, kind=EntryKind.DIR)
    own = OwnNames(new_paths=frozenset({path}))

    assert explains_as_self(old=record, new=record, classification=times, own=own) is expected


Tally = dict[tuple[DiffCategory, bool, bool], int]

TALLY: Tally = {
    (DiffCategory.ADDED, False, False): 3,
    (DiffCategory.METADATA, True, False): 5,
    (DiffCategory.MODIFIED, False, True): 7,
    (DiffCategory.SELF, False, False): 11,
    (DiffCategory.METADATA, True, True): 13,
}


@pytest.mark.os_agnostic
def test_summarise_hides_self_noise_and_volatile_by_default() -> None:
    visible, _ = summarise(TALLY, include=NO_GROUPS)
    assert list(visible) == list(DiffCategory)
    assert visible == dict.fromkeys(DiffCategory, 0) | {DiffCategory.ADDED: 3}


@pytest.mark.os_agnostic
def test_summarise_shows_a_group_when_included() -> None:
    with_self, _ = summarise(TALLY, include=frozenset({IncludeGroup.SELF}))
    assert with_self[DiffCategory.SELF] == 11
    with_noise, _ = summarise(TALLY, include=frozenset({IncludeGroup.NOISE}))
    assert with_noise[DiffCategory.METADATA] == 5
    with_volatile, _ = summarise(TALLY, include=frozenset({IncludeGroup.VOLATILE}))
    assert with_volatile[DiffCategory.MODIFIED] == 7
    assert with_volatile[DiffCategory.METADATA] == 0


@pytest.mark.os_agnostic
def test_the_hidden_totals_ignore_include() -> None:
    expected = {IncludeGroup.NOISE: 18, IncludeGroup.VOLATILE: 20, IncludeGroup.SELF: 11}
    for include in (NO_GROUPS, frozenset(IncludeGroup)):
        _, hidden = summarise(TALLY, include=include)
        assert hidden == expected
        assert list(hidden) == list(IncludeGroup)


@pytest.mark.os_agnostic
def test_a_noise_row_inside_a_volatile_path_needs_both_groups_to_show() -> None:
    tally: Tally = {(DiffCategory.METADATA, True, True): 13}
    for include in (frozenset({IncludeGroup.NOISE}), frozenset({IncludeGroup.VOLATILE})):
        visible, _ = summarise(tally, include=include)
        assert visible[DiffCategory.METADATA] == 0
    both, _ = summarise(tally, include=frozenset({IncludeGroup.NOISE, IncludeGroup.VOLATILE}))
    assert both[DiffCategory.METADATA] == 13


@pytest.mark.os_agnostic
def test_a_noise_self_row_counts_only_as_self() -> None:
    tally: Tally = {(DiffCategory.SELF, True, True): 4}
    _, hidden = summarise(tally, include=NO_GROUPS)
    assert hidden == {IncludeGroup.NOISE: 0, IncludeGroup.VOLATILE: 0, IncludeGroup.SELF: 4}
    visible, _ = summarise(tally, include=frozenset(IncludeGroup))
    assert visible[DiffCategory.SELF] == 4


def _placeholder(error: str = "PermissionError") -> FileRecord:
    """The row the walker stores for an entry it could not stat: kind ``other`` and the error."""
    return FileRecord(rel_path="a/file.txt", kind=EntryKind.OTHER, error=error)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("placeholder_side", ["old", "new"])
def test_an_error_placeholder_on_one_side_is_metadata_with_error(placeholder_side: str) -> None:
    """An entry unreadable in one snapshot is not a kind change: only its error is known to differ."""
    old, new = (_placeholder(), rec()) if placeholder_side == "old" else (rec(), _placeholder())
    result = classify(old, new, comparable=frozenset(Capability))
    assert result == Classification(category=DiffCategory.METADATA, changed=("error",), noise=False)


@pytest.mark.os_agnostic
def test_an_error_placeholder_beside_a_real_other_entry_reports_only_the_error() -> None:
    """A fifo (kind ``other``, readable) beside a placeholder: its times are not compared with unknowns."""
    fifo = FileRecord(rel_path="a/file.txt", kind=EntryKind.OTHER, mode=0o10644, mtime_ns=1_000, atime_ns=1_000)
    result = classify(fifo, _placeholder(), comparable=frozenset(Capability))
    assert result == Classification(category=DiffCategory.METADATA, changed=("error",), noise=False)


@pytest.mark.os_agnostic
def test_two_placeholders_with_the_same_error_are_unchanged() -> None:
    assert classify(_placeholder(), _placeholder(), comparable=frozenset(Capability)) is None


@pytest.mark.os_agnostic
def test_two_placeholders_with_different_errors_are_metadata_with_error() -> None:
    result = classify(_placeholder("PermissionError"), _placeholder("FileNotFoundError"))
    assert result == Classification(category=DiffCategory.METADATA, changed=("error",), noise=False)


@pytest.mark.os_agnostic
def test_a_readable_entry_with_an_error_is_no_placeholder_and_its_kind_change_counts() -> None:
    """A file whose content could not be read keeps its kind; a later directory there is a kind change."""
    unreadable_file = rec(hash_state=HashState.ERROR, content_hash=None, error="PermissionError")
    directory = rec(kind=EntryKind.DIR, size=None, hash_state=HashState.NOT_APPLICABLE, content_hash=None)
    result = classify(unreadable_file, directory)
    assert result == Classification(category=DiffCategory.TYPE_CHANGED, changed=("kind",), noise=False)


@pytest.mark.os_agnostic
def test_a_placeholder_beside_a_readable_entry_with_the_same_error_class_is_still_reported() -> None:
    """Unreadable as an entry versus readable with unreadable content: the error text is equal,
    but what could be read is not, so the pair is a change."""
    unreadable_content = rec(hash_state=HashState.ERROR, content_hash=None, error="PermissionError")
    result = classify(_placeholder("PermissionError"), unreadable_content)
    assert result == Classification(category=DiffCategory.METADATA, changed=("error",), noise=False)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("field", ["mtime_ns", "atime_ns", "ctime_ns", "birth_ns"])
@pytest.mark.parametrize("far", [2**63, -(2**63) - 1], ids=["after-2262", "before-1678"])
@pytest.mark.parametrize("unknown_side", ["old", "new"])
def test_an_unknown_time_beside_one_beyond_64_bits_is_a_change(field: str, far: int, unknown_side: str) -> None:
    """A snapshot keeps the exact time, so an unknown one says something else about the file."""
    unknown, exact = rec(**{field: None}), rec(**{field: far})
    old, new = (unknown, exact) if unknown_side == "old" else (exact, unknown)
    result = classify(old, new, comparable=frozenset(Capability))
    assert result == Classification(category=DiffCategory.METADATA, changed=(field,), noise=field == "atime_ns")


@pytest.mark.os_agnostic
def test_an_unknown_time_beside_one_inside_64_bits_is_a_change() -> None:
    result = classify(rec(mtime_ns=None), rec(mtime_ns=2**63 - 1))
    assert result == Classification(category=DiffCategory.METADATA, changed=("mtime_ns",), noise=False)


@pytest.mark.os_agnostic
def test_two_different_times_beyond_64_bits_are_a_change() -> None:
    result = classify(rec(mtime_ns=2**63), rec(mtime_ns=2**64))
    assert result == Classification(category=DiffCategory.METADATA, changed=("mtime_ns",), noise=False)
